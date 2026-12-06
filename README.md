# lutron2mqtt

lutron2mqtt connects Lutron Caséta devices to an MQTT broker through the Caséta hub on your LAN. It talks LEAP on TCP 8081 and publishes switches, dimmers, and Pico remotes as MQTT devices, with optional Home Assistant discovery.

The bridge is under construction. The `run` and `pair` commands are stubs, and the image is not published yet.

## Requirements

- A Caséta hub with a fixed address, such as a DHCP reservation.
- An MQTT 5 broker.
- A computer on the same LAN as the hub, to pair once. Pairing needs TCP 8083 and TCP 8081 to the hub. The bridge needs TCP 8081 only.

## Quick start

Pair the bridge once, then run it with a config file:

```bash
lutron2mqtt pair --host 192.0.2.10 --out ./pairing
lutron2mqtt run --config /run/config/lutron2mqtt.yaml
```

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

## Home Assistant

Set `homeassistant.enabled: true` to publish discovery messages.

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
