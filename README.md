# ARM-HUB Panel Helm chart

Чарт разворачивает панель с встроенным веб-интерфейсом в Kubernetes. Требуются
Helm 3 или 4, Kubernetes 1.25+ и StorageClass для постоянных томов
(либо заранее созданные PVC).

## Состав

| Компонент | По умолчанию | Внешний сервис |
| --- | --- | --- |
| Панель | Deployment, одна реплика | — |
| PostgreSQL | StatefulSet и PVC | `postgresql.enabled=false`, `postgresql.external.host` |
| VictoriaMetrics | Контейнер в pod панели | `victoriametrics.enabled=false`, `victoriametrics.external.url` |
| Redis/Valkey | Выключен; опциональный StatefulSet | `redis.external.host` |
| etcd | Выключен; опциональный StatefulSet | `etcd.external.endpoints` |

PostgreSQL остаётся обязательным основным хранилищем. Redis/Valkey и etcd —
подготовленная инфраструктура для будущих модулей: чарт умеет разворачивать их
или передавать параметры существующих сервисов, но текущий backend ещё не
использует эти подключения. Они не заменяют PostgreSQL.

Встроенные сервисы работают в одном экземпляре. Встроенный etcd не
настраивает TLS и аутентификацию клиентов; для защищённого или отказоустойчивого
окружения следует подключать существующие кластеры. NetworkPolicy ограничивает
входящие подключения к встроенным хранилищам pod панели в том же namespace.
Для применения политики нужен поддерживающий её CNI.

Для выбора Valkey вместо Redis задайте `redis.engine=valkey`. Образ и команды
запуска/проверки готовности выбираются автоматически; при необходимости образ
можно переопределить через `redis.image`. Пароль, TLS, PVC и переменные `REDIS_*`
остаются общими. См. [`examples/valkey.yaml`](examples/valkey.yaml).
Для существующего Valkey укажите `redis.external.host` и оставьте
`redis.enabled=false`. Одновременно оба движка чарт не разворачивает.

## Установка

Из корня репозитория `panel`:

```bash
helm upgrade --install armhub ./charts/armhub-panel \
  --namespace armhub --create-namespace \
  --set-string image.tag="PUBLISHED_TAG_OR_COMMIT" \
  --wait --timeout 10m
```

Укажите существующий тег образа `ghcr.io/apmhub/panel`: CI публикует тег релиза
или хеш коммита. Чарт намеренно не подставляет вымышленный тег или `latest`.
Для другого registry задайте `image.repository`; для закрытого — `imagePullSecrets`.
При сборке локального образа загрузите его в кластер и укажите его repository/tag.

По умолчанию создаются PostgreSQL и VictoriaMetrics. Пароли администратора,
PostgreSQL и секрет JWT генерируются при установке. При обновлении Helm читает
существующие Secret через `lookup` и сохраняет значения. При рендеринге без
доступа к кластеру (`helm template`) генерируются новые тестовые значения.
Для GitOps используйте заранее созданные Secret через `existingSecret`.

```bash
kubectl -n armhub port-forward svc/armhub-armhub-panel 8080:8080 8443:8443
kubectl -n armhub get secret armhub-armhub-panel-auth \
  -o jsonpath='{.data.admin-password}' | base64 --decode
```

Логин по умолчанию — `admin`. `ADMIN_PASSWORD` используется для первоначального
создания пользователя. Изменение Secret не меняет пароль уже существующей
учётной записи в БД. Аналогично изменение PostgreSQL Secret не выполняет
`ALTER ROLE` для уже инициализированного тома PostgreSQL.

## Внутренние и внешние сервисы

Пример со всеми встроенными сервисами:

```bash
helm upgrade --install armhub ./charts/armhub-panel -n armhub --create-namespace \
  -f charts/armhub-panel/examples/bundled.yaml \
  --set-string image.tag="PUBLISHED_TAG_OR_COMMIT" --wait --timeout 10m
```

Для существующих сервисов используйте
[`examples/external-services.yaml`](examples/external-services.yaml).
Замените адреса и имена Secret своими значениями; все Secret должны находиться
в namespace релиза.

```yaml
postgresql:
  enabled: false
  external:
    host: postgres.example.com
    port: 5432
  auth:
    username: armhub
    database: armhub
    existingSecret: armhub-postgresql
    passwordKey: password
  tls:
    sslMode: verify-full
    existingSecret: postgres-ca
```

База `armhub` и пользователь должны существовать. При запуске backend создаёт
и изменяет таблицы и индексы, поэтому пользователю необходимы соответствующие
DDL-права в выделенной базе/схеме. Чарт не изменяет настройки внешнего сервера.
Init-контейнер проверяет реальное SQL-подключение с теми же реквизитами и TLS,
после чего запускается панель. При недоступности сервер будет проверяться
повторно в рамках перезапусков init-контейнера.

| Secret | Ключи |
| --- | --- |
| `auth.existingSecret` | `admin-password`, `jwt-secret`, опционально `vnc-password`; имена меняются через `auth.secretKeys` |
| `postgresql.auth.existingSecret` | `password` или `postgresql.auth.passwordKey` |
| `redis.auth.existingSecret` | `password` или `redis.auth.passwordKey` |
| `etcd.auth.existingSecret` | `password` или `etcd.auth.passwordKey`; имя пользователя — `etcd.auth.username` |
| `<service>.tls.existingSecret` | `ca.crt`; для mTLS также сертификат и ключ, указанные в `certKey` и `keyKey` |

Для PostgreSQL доступны режимы `disable`, `require`, `verify-ca`, `verify-full`.
Последние два в этом чарте требуют Secret с CA. При необходимости клиентского
сертификата укажите `postgresql.tls.certKey` и `postgresql.tls.keyKey`.
Для внешнего Redis TLS включается через `redis.tls.enabled=true`;
для etcd задайте HTTPS-адреса. Секретные значения передаются через
`secretKeyRef`, сертификаты монтируются как файлы.

Контракт окружения для будущих интеграций:

| Сервис | Переменные окружения |
| --- | --- |
| Redis/Valkey | `REDIS_HOST`, `REDIS_PORT`, `REDIS_USERNAME`, `REDIS_PASSWORD`, `REDIS_DB`, `REDIS_TLS_ENABLED`, `REDIS_CACERT`, `REDIS_CERT`, `REDIS_KEY` |
| etcd | `ETCD_ENDPOINTS` (адреса через запятую), `ETCD_USERNAME`, `ETCD_PASSWORD`, `ETCD_CACERT`, `ETCD_CERT`, `ETCD_KEY` |

Необязательные переменные паролей и сертификатов добавляются только при наличии
соответствующей настройки. Redis без аутентификации можно подключить, оставив
параметры `redis.auth` пустыми. Встроенный Redis всегда использует пароль.

## Метрики и доступ к нодам

VictoriaMetrics опрашивает `/metrics` нод по pull-модели. Встроенный экземпляр
размещён рядом с панелью и видит обновляемый `targets.json` через общий `emptyDir`.
История метрик хранится на PVC. Ноды также передают heartbeat через WebSocket.

При использовании внешней VictoriaMetrics настройте опрос нод на её стороне.
Локальный файл `targets.json` панели не передаётся внешнему серверу. Указанный
`victoriametrics.external.url` используется для запросов метрик из панели.
Дополнительные CA и настройки при необходимости можно передать через
`extraEnv`, `extraEnvFrom`, `extraVolumes` и `extraVolumeMounts`.

Кластеру нужен сетевой доступ к нодам на порт 9100, а для SSH/VNC — на порты,
настроенные в `panel.ssh` и `panel.vnc`. Нодам нужен доступ к панели на 8443.

`ingress.enabled` публикует только HTTP-интерфейс и API. mTLS-соединение нод
должно доходить до порта 8443 без завершения клиентского TLS на HTTP ingress:
используйте `service.type=LoadBalancer`, `NodePort` или TCP/TLS passthrough
контроллера. Обычный HTTP Ingress не публикует mTLS автоматически.
Текущие установочные команды приложения предполагают внешний доступ на порты
8080/8443; при изменении внешних портов необходимо учитывать эту логику.

## PKI, SSH и установка нод

Панель генерирует PKI в `/var/lib/armhub/certs` на постоянном томе. Можно вместо
этого задать `mtls.existingSecret` с шестью файлами: `ca.crt`, `ca.key`,
`server.crt`, `server.key`, `node.crt`, `node.key`. Все шесть требуются текущей
реализацией проверки сертификатов. Secret монтируется только для чтения.

Для SSH-терминала задайте `panel.ssh.existingSecret` с приватным ключом
`id_ed25519` (имя ключа настраивается через `privateKeyKey`). Соответствующий
публичный ключ должен быть разрешён на управляемых машинах.

Для скачивания и OTA-обновления нод нужны бинарники `armnode-linux-amd64` и/или
`armnode-linux-arm64` в `/app/bin`. Чарт позволяет смонтировать содержащий их
PVC через `agentBinaries.existingClaim`. Базовый Dockerfile панели сам эти
бинарники не собирает.

## Хранение и обновления

`persistence` хранит PKI панели и историю встроенной VictoriaMetrics. Каждое
встроенное хранилище имеет собственный `persistence`. Можно задать StorageClass,
размер тома или `existingClaim`. Отключение хранения подходит для временного
стенда: замена pod удаляет данные и сгенерированную PKI, что потребует повторной
настройки доверия на нодах.

Панель работает строго в одной реплике: её WebSocket-сессии, часть состояния
и пользовательские Runbooks хранятся в памяти процесса. Стратегия `Recreate`
исключает одновременный запуск двух экземпляров с общей PKI и RWO-томом.
Обновление сопровождается кратким перерывом в работе.

PVC панели создаётся как обычный ресурс релиза и удаляется при `helm uninstall`,
если не задать `persistence.annotations.helm.sh/resource-policy: keep`.
Тома из `volumeClaimTemplates` StatefulSet по умолчанию сохраняются Kubernetes;
внешние PVC чарт не создаёт и не удаляет. Резервное копирование настраивается
отдельно. После обновления внешнего Secret перезапустите соответствующий workload,
чтобы применились новые переменные окружения.

## Проверки

```bash
helm lint charts/armhub-panel --set-string image.tag=test --strict
helm template armhub charts/armhub-panel --set-string image.tag=test
python -m pip install PyYAML
python charts/armhub-panel/tests/test_chart.py
```

Проверки не обращаются к Kubernetes: проверяются варианты встроенных/внешних
сервисов, Secrets, TLS, PVC, монтирование файлов, порты, Ingress и отклонение
противоречивых настроек. Для проверки реального запуска необходим отдельный
тестовый кластер с доступом к образам и нодам.

Использованные справочные материалы:
[Helm values](https://helm.sh/docs/chart_best_practices/values/),
[тома Kubernetes](https://kubernetes.io/docs/concepts/storage/volumes/),
[VictoriaMetrics](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/),
[контейнеры etcd](https://etcd.io/docs/v3.6/op-guide/container/),
[образ Valkey](https://hub.docker.com/r/valkey/valkey).
