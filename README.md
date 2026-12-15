# lutron2mqtt

lutron2mqtt connects Lutron Caséta devices to an MQTT broker through the Caséta hub on your LAN. It talks LEAP on TCP 8081 and publishes switches, dimmers, and Pico remotes as MQTT devices, with optional Home Assistant discovery.

The bridge is under construction. The `pair` command is a stub.

## Requirements

- A Caséta hub with a fixed address, such as a DHCP reservation.
- An MQTT 5 broker.
- A computer on the same LAN as the hub, to pair once. Pairing needs TCP 8083 and TCP 8081 to the hub. The bridge needs TCP 8081 only.

## Pairing

Pairing creates the client certificate that the bridge uses to talk to the hub. You do it once.

Give the hub a fixed address first, with a DHCP reservation on your router. The bridge connects to this address, and the fingerprint that pairing records belongs to this hub.

The computer that pairs needs TCP 8083 and TCP 8081 to the hub. `pair` asks you to press the small button on the back of the hub.

### From the published image

The image is not published until the first release. Until then, pair from a checkout (see the next section).

With Docker:

```bash
docker run --rm -it -v "$PWD/pairing:/pairing" ghcr.io/windsorcli/lutron2mqtt pair --host 192.0.2.10 --out /pairing
```

The image runs as a non-root user. If the command fails with a permission error on `/pairing`, add `--user "$(id -u):$(id -g)"` before the image name.

In a cluster, run the image as a one-off pod that writes to a volume. The image has no shell and no `tar`, so `kubectl cp` does not work; use a volume that you can read afterward. This example uses an existing PersistentVolumeClaim named `lutron-pairing`:

```bash
kubectl run lutron2mqtt-pair --rm -it --restart=Never \
  --image=ghcr.io/windsorcli/lutron2mqtt \
  --overrides='{"spec":{"securityContext":{"fsGroup":65532},"containers":[{"name":"lutron2mqtt-pair","image":"ghcr.io/windsorcli/lutron2mqtt","stdin":true,"tty":true,"args":["pair","--host","192.0.2.10","--out","/pairing"],"volumeMounts":[{"name":"pairing","mountPath":"/pairing"}]}],"volumes":[{"name":"pairing","persistentVolumeClaim":{"claimName":"lutron-pairing"}}]}}'
```

The pod must be able to reach the hub address. Copy the four files from the volume into a Kubernetes Secret, then delete the claim.

### From a checkout

```bash
uv sync --frozen
uv run lutron2mqtt pair --host 192.0.2.10 --out ./pairing
```

### Output files

`pair` writes four files to the `--out` directory:

| File | Content |
| --- | --- |
| `ca.crt` | The certificate authority that signed the client certificate. |
| `client.crt` | The client certificate. |
| `client.key` | The client private key. The file has mode 0600. |
| `hub.sha256` | The fingerprint of the hub certificate. Use it as `lutron.hub_fingerprint`. |

`client.key` gives full control of all Lutron devices. Put the files in your secret store, such as a Kubernetes Secret or a Docker secret, and mount them in the bridge. Never commit them to git. Delete the local copies after you store them.

## Quick start

After you pair, run the bridge with a config file:

```bash
lutron2mqtt run --config /run/config/lutron2mqtt.yaml
```

## Verify the image

Each release publishes `ghcr.io/windsorcli/lutron2mqtt:<version>` for `linux/amd64` and `linux/arm64`. The release workflow signs the image with cosign (keyless) and attaches an SBOM and a build provenance attestation. Replace `v0.1.0` with the version that you run.

Check the signature and the SBOM attestation with [cosign](https://github.com/sigstore/cosign):

```bash
IMAGE=ghcr.io/windsorcli/lutron2mqtt:v0.1.0
IDENTITY='^https://github.com/windsorcli/lutron2mqtt/\.github/workflows/release\.yaml@refs/tags/v'
ISSUER=https://token.actions.githubusercontent.com

cosign verify "$IMAGE" \
  --certificate-identity-regexp "$IDENTITY" --certificate-oidc-issuer "$ISSUER"
cosign verify-attestation "$IMAGE" --type spdxjson \
  --certificate-identity-regexp "$IDENTITY" --certificate-oidc-issuer "$ISSUER"
```

Check the build provenance with the [GitHub CLI](https://cli.github.com/):

```bash
gh attestation verify oci://ghcr.io/windsorcli/lutron2mqtt:v0.1.0 --repo windsorcli/lutron2mqtt
```

Each command exits non-zero when a check fails. To pin a deployment, use the image digest instead of the tag.

## Configuration

The bridge reads one YAML file. Every secret is a path in a `*_file` setting, and a secret value in the file is an error.

```yaml
mqtt:
  host: broker.example.com
  user: lutron2mqtt
  password_file: /run/secrets/mqtt/password
lutron:
  host: 192.0.2.10
  ca_file: /run/secrets/lutron/ca.crt
  cert_file: /run/secrets/lutron/client.crt
  key_file: /run/secrets/lutron/client.key
  hub_fingerprint: "<64 hex digits>"
base_topic: lutron2mqtt
log_level: info
```

| Setting | Default |
| --- | --- |
| `mqtt.client_id` | `lutron2mqtt` |
| `base_topic` | `lutron2mqtt` |
| `lutron.port` | `8081` |
| `lutron.host`, `lutron.ca_file`, `lutron.cert_file`, `lutron.key_file`, `lutron.hub_fingerprint` | Required |

## Topics

`<base>` is `base_topic`. `<id>` is the LEAP device ID. `<n>` is a Pico button number.

| Topic | Retained | Content |
| --- | --- | --- |
| `<base>/bridge/state` | yes | `online` or `offline`. The broker sets `offline` when the bridge is lost. |
| `<base>/bridge/info` | yes | The bridge version, the LEAP version, and the hub connection state, as JSON. |
| `<base>/bridge/devices` | yes | A JSON list of all devices, with the ID, type, name, hub name, area, and `exposes` of each. `name` is `<area> <hub name>`, for example `Loft Pico`, or the hub name when the device has no area. `exposes` lists the settings of the device in a subset of the Zigbee2MQTT `exposes` format. A dimmer has one `light` expose with a `state` feature on property `power` (`ON` or `OFF`) and a `brightness` feature on property `brightness` (0 to 100). A switch has one `switch` expose with the `state` feature. Each feature has `access` 7. Any other device has an empty list. |
| `<base>/hub/availability` | yes | `online` while the bridge has a LEAP session. Else `offline`. |
| `<base>/<id>/power/state` | yes | `ON` or `OFF`, for a switch or a dimmer. |
| `<base>/<id>/power/set` | no | Send `ON` or `OFF`. |
| `<base>/<id>/brightness/state` | yes | The level, 0 to 100, for a dimmer. |
| `<base>/<id>/brightness/set` | no | Send a level from 0 to 100. Level 0 turns the dimmer off. |
| `<base>/<id>/button_<n>/action` | no | One Pico button event, as `{"event_type": "<type>"}`. |

The event type is `press`, `release`, `multi_tap`, or `long_hold`. A Pico event that happens while the hub session or the broker session is down is lost.

The bridge ignores a `set` message that is retained, has an unknown device or key, or has an invalid payload. It limits each device to 5 commands each second, with a burst of 10.

## Home Assistant

Set `homeassistant.enabled: true` to publish discovery messages. The bridge makes one device for each Lutron device. The device has the same `name` as in `<base>/bridge/devices`. Its entities are:

- A switch is a `switch` entity.
- A dimmer is a `light` entity with brightness from 0 to 100.
- Each Pico button is an `event` entity.

The bridge publishes the messages again when Home Assistant sends `online` to `homeassistant/status`. Fans, shades, and occupancy sensors are listed in `<base>/bridge/devices` and have no entity.

## Metrics

Set `metrics.enabled: true` to serve Prometheus metrics on `GET /metrics` at `metrics.port` (default 9464).

| Metric | Labels |
| --- | --- |
| `lutron2mqtt_build_info` | `version` |
| `lutron2mqtt_mqtt_connected` | None |
| `lutron2mqtt_hub_connected` | None |
| `lutron2mqtt_hub_reconnects_total` | None |
| `lutron2mqtt_commands_total` | `device_id`, `result` (`accepted`, `rejected`, `rate_limited`) |
| `lutron2mqtt_button_events_total` | `device_id` |

## Security

The bridge never calls a Lutron cloud service. The client key gives full control of all Lutron devices, so keep it in a mounted secret file.

To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Development

```bash
uv sync --frozen
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

## License

[MPL-2.0](LICENSE)
