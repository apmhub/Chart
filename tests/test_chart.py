"""Offline chart contract checks. Requires Helm and PyYAML; no cluster is used."""

import base64
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


CHART = Path(__file__).resolve().parents[1]


class UniqueKeyLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ValueError(f"Duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping
)


def render(values=None, values_file=None, release="test"):
    with tempfile.TemporaryDirectory() as directory:
        defaults = Path(directory) / "defaults.yaml"
        defaults.write_text("image:\n  tag: test\n", encoding="utf-8")
        args = ["helm", "template", release, str(CHART), "-f", str(defaults)]
        if values_file:
            args += ["-f", str(values_file)]
        if values:
            overrides = Path(directory) / "values.yaml"
            overrides.write_text(yaml.safe_dump(values), encoding="utf-8")
            args += ["-f", str(overrides)]
        result = subprocess.run(args, capture_output=True, encoding="utf-8")
    if result.returncode:
        raise ValueError(result.stderr)
    return [doc for doc in yaml.load_all(result.stdout, Loader=UniqueKeyLoader) if doc]


def resource(docs, kind, suffix=None):
    return next(
        d for d in docs
        if d["kind"] == kind and (not suffix or d["metadata"]["name"].endswith(suffix))
    )


def pod(docs):
    return resource(docs, "Deployment")["spec"]["template"]["spec"]


def config(docs):
    return next(d["data"] for d in docs if d["kind"] == "ConfigMap" and "POSTGRES_HOST" in d["data"])


class ChartTests(unittest.TestCase):
    def assert_contract(self, docs):
        identities = set()
        for doc in docs:
            name = doc["metadata"]["name"]
            self.assertLessEqual(len(name), 63)
            identity = (doc["kind"], name)
            self.assertNotIn(identity, identities)
            identities.add(identity)
            if doc["kind"] == "ConfigMap":
                self.assertTrue(all(isinstance(v, str) for v in doc["data"].values()))
            if doc["kind"] not in ("Deployment", "StatefulSet"):
                continue
            spec = doc["spec"]
            labels = spec["template"]["metadata"]["labels"]
            for key, value in spec["selector"]["matchLabels"].items():
                self.assertEqual(labels[key], value)
            ps = spec["template"]["spec"]
            volume_names = {v["name"] for v in ps.get("volumes", [])}
            volume_names.update(v["metadata"]["name"] for v in spec.get("volumeClaimTemplates", []))
            for container in ps["containers"] + ps.get("initContainers", []):
                self.assertIn(":", container["image"])
                self.assertTrue(all(isinstance(e.get("value", ""), str) for e in container.get("env", [])))
                for mount in container.get("volumeMounts", []):
                    self.assertIn(mount["name"], volume_names)
        for service in (d for d in docs if d["kind"] == "Service"):
            self.assertTrue(any(
                all(d["spec"]["template"]["metadata"]["labels"].get(k) == v for k, v in service["spec"]["selector"].items())
                for d in docs if d["kind"] in ("Deployment", "StatefulSet")
            ))

    def test_default_stack(self):
        docs = render()
        self.assert_contract(docs)
        self.assertEqual([d["metadata"]["labels"]["app.kubernetes.io/component"] for d in docs if d["kind"] == "StatefulSet"], ["postgresql"])
        self.assertEqual({c["name"] for c in pod(docs)["containers"]}, {"panel", "victoriametrics"})
        self.assertEqual(config(docs)["VICTORIA_URL"], "http://127.0.0.1:8428")
        self.assertNotIn("REDIS_HOST", config(docs))
        self.assertEqual(resource(docs, "Deployment")["spec"]["strategy"]["type"], "Recreate")

    def test_bundled_services(self):
        docs = render(values_file=CHART / "examples/bundled.yaml")
        self.assert_contract(docs)
        self.assertEqual(len([d for d in docs if d["kind"] == "StatefulSet"]), 3)
        self.assertEqual(len([d for d in docs if d["kind"] == "NetworkPolicy"]), 3)
        self.assertEqual(config(docs)["ETCD_ENDPOINTS"], "http://test-armhub-panel-etcd:2379")
        pg = resource(docs, "StatefulSet", "postgresql")
        self.assertEqual(pg["spec"]["template"]["spec"]["securityContext"]["runAsUser"], 70)

    def test_external_services_and_tls(self):
        docs = render(values_file=CHART / "examples/external-services.yaml")
        self.assert_contract(docs)
        self.assertFalse(any(d["kind"] in ("StatefulSet", "NetworkPolicy", "Secret") for d in docs))
        self.assertEqual(len(pod(docs)["containers"]), 1)
        cfg = config(docs)
        self.assertEqual(cfg["POSTGRES_HOST"], "postgres.example.com")
        self.assertEqual(cfg["POSTGRES_SSLMODE"], "verify-full")
        self.assertEqual(cfg["REDIS_TLS_ENABLED"], "true")
        self.assertEqual(len(cfg["ETCD_ENDPOINTS"].split(",")), 3)
        for container in pod(docs)["containers"] + pod(docs)["initContainers"]:
            self.assertIn("postgresql-tls", {m["name"] for m in container["volumeMounts"]})
        self.assertFalse(any("PASSWORD" in key or "TOKEN" in key for key in cfg))

    def test_valkey_alternative(self):
        docs = render(values_file=CHART / "examples/valkey.yaml")
        self.assert_contract(docs)
        caches = [d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"].endswith("-redis")]
        self.assertEqual(len(caches), 1)
        cache = caches[0]["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(cache["image"], "valkey/valkey:8-alpine")
        self.assertIn("exec valkey-server", cache["args"][0])
        self.assertIn("valkey-cli ping", cache["readinessProbe"]["exec"]["command"][-1])
        self.assertEqual(config(docs)["REDIS_HOST"], "test-armhub-panel-redis")

    def test_external_valkey(self):
        docs = render({"redis": {"engine": "valkey", "external": {"host": "valkey.example.com"}, "auth": {"existingSecret": "valkey-auth"}}})
        self.assert_contract(docs)
        self.assertEqual(config(docs)["REDIS_HOST"], "valkey.example.com")
        self.assertFalse(any(d["kind"] == "StatefulSet" and d["metadata"]["name"].endswith("-redis") for d in docs))

    def test_custom_cache_image(self):
        docs = render({"redis": {"enabled": True, "engine": "valkey", "image": "registry.example.com/valkey:custom"}})
        cache = resource(docs, "StatefulSet", "redis")["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(cache["image"], "registry.example.com/valkey:custom")

    def test_existing_claims_and_secrets(self):
        docs = render({
            "persistence": {"existingClaim": "panel-data"},
            "postgresql": {"persistence": {"existingClaim": "pg-data"}},
            "auth": {"existingSecret": "login", "secretKeys": {"adminPassword": "admin", "jwtSecret": "jwt"}},
            "mtls": {"existingSecret": "pki"},
            "panel": {"ssh": {"existingSecret": "ssh"}},
            "agentBinaries": {"existingClaim": "binaries"},
        })
        self.assert_contract(docs)
        self.assertFalse(any(d["kind"] == "PersistentVolumeClaim" for d in docs))
        self.assertNotIn("volumeClaimTemplates", resource(docs, "StatefulSet")["spec"])
        self.assertEqual(config(docs)["CERTS_DIR"], "/etc/armhub/mtls")
        env = {e["name"]: e for e in pod(docs)["containers"][0]["env"]}
        self.assertEqual(env["ADMIN_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "login", "key": "admin"})
        pki = next(v for v in pod(docs)["volumes"] if v["name"] == "mtls")
        self.assertEqual(len(pki["secret"]["items"]), 6)

    def test_ephemeral_storage(self):
        overrides = {name: {"enabled": True, "persistence": {"enabled": False}} for name in ("redis", "etcd")}
        overrides.update({"persistence": {"enabled": False}, "postgresql": {"persistence": {"enabled": False}}})
        docs = render(overrides)
        self.assert_contract(docs)
        self.assertFalse(any(d["kind"] == "PersistentVolumeClaim" for d in docs))
        self.assertTrue(all("volumeClaimTemplates" not in d["spec"] for d in docs if d["kind"] == "StatefulSet"))

    def test_custom_ports_ingress_and_extensions(self):
        docs = render({
            "service": {"type": "NodePort", "httpPort": 80, "httpNodePort": 30080, "mtlsNodePort": 30443},
            "ingress": {"enabled": True, "className": "nginx"},
            "extraEnv": [{"name": "CUSTOM", "value": "value"}],
            "extraVolumes": [{"name": "custom", "emptyDir": {}}],
            "extraVolumeMounts": [{"name": "custom", "mountPath": "/custom"}],
        })
        self.assert_contract(docs)
        ports = resource(docs, "Service", "panel")["spec"]["ports"]
        self.assertEqual({p["nodePort"] for p in ports}, {30080, 30443})
        ingress = resource(docs, "Ingress")["spec"]
        self.assertEqual(ingress["rules"][0]["http"]["paths"][0]["backend"]["service"]["port"], {"name": "http"})

    def test_external_postgres_client_certificates(self):
        docs = render({"postgresql": {"enabled": False, "external": {"host": "db.example.com"}, "auth": {"existingSecret": "pg"}, "tls": {"sslMode": "verify-full", "existingSecret": "pg-tls", "certKey": "client.crt", "keyKey": "client.key"}}})
        self.assert_contract(docs)
        self.assertEqual(config(docs)["POSTGRES_SSLKEY"], "/etc/armhub/postgresql-tls/tls.key")
        init_env = {e["name"]: e.get("value") for e in pod(docs)["initContainers"][0]["env"]}
        self.assertEqual(init_env["PGSSLKEY"], config(docs)["POSTGRES_SSLKEY"])

    def test_credentials_stay_in_secrets(self):
        docs = render({"auth": {"adminPassword": "example-secret"}, "postgresql": {"auth": {"password": "pg-secret"}}})
        secret = resource(docs, "Secret", "auth")
        self.assertEqual(base64.b64decode(secret["data"]["admin-password"]), b"example-secret")
        self.assertGreaterEqual(len(base64.b64decode(secret["data"]["jwt-secret"])), 32)
        for doc in docs:
            if doc["kind"] != "Secret":
                self.assertNotIn("example-secret", yaml.safe_dump(doc))
                self.assertNotIn("pg-secret", yaml.safe_dump(doc))

    def test_invalid_configurations(self):
        cases = [
            {"redis": {"engine": "invalid"}},
            {"image": {"tag": ""}},
            {"replicaCount": 2},
            {"replicaCount": 1.5},
            {"postgresql": {"enabled": False}},
            {"postgresql": {"enabled": False, "external": {"host": "db"}}},
            {"postgresql": {"external": {"host": "db"}}},
            {"postgresql": {"tls": {"sslMode": "prefer"}}},
            {"postgresql": {"enabled": False, "external": {"host": "db"}, "auth": {"existingSecret": "pg"}, "tls": {"sslMode": "verify-full"}}},
            {"redis": {"enabled": True, "external": {"host": "redis"}}},
            {"redis": {"enabled": True, "tls": {"enabled": True}}},
            {"etcd": {"enabled": True, "external": {"endpoints": ["http://etcd:2379"]}}},
            {"etcd": {"tls": {"certKey": "client.crt"}}},
            {"etcd": {"external": {"endpoints": ["invalid"]}}},
            {"victoriametrics": {"enabled": False}},
            {"victoriametrics": {"external": {"url": "http://vm"}}},
            {"persistence": {"enabled": False, "existingClaim": "data"}},
            {"service": {"httpPort": 8443}},
            {"postgresql": {"external": {"port": 99999}}},
            {"imag": {"tag": "typo"}},
        ]
        for values in cases:
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    render(values)

    def test_long_release_name(self):
        self.assert_contract(render(release="release-" + "a" * 40))


if __name__ == "__main__":
    unittest.main()
