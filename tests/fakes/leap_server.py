"""A LEAP server on loopback for tests, with certificates that the tests make at run time."""

import asyncio
import contextlib
import datetime
import hashlib
import json
import re
import ssl
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

LEAP_VERSION = 1.115


@dataclass(frozen=True)
class Pki:
    """A CA, a hub certificate, and a client certificate, all on disk."""

    ca_file: Path
    hub_cert_file: Path
    hub_key_file: Path
    cert_file: Path
    key_file: Path
    fingerprint: str


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _cert(
    subject: str,
    key: ec.EllipticCurvePrivateKey,
    issuer: str,
    issuer_key: ec.EllipticCurvePrivateKey,
    *,
    ca: bool,
) -> x509.Certificate:
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    return builder.sign(issuer_key, hashes.SHA256())


def make_pki(directory: Path) -> Pki:
    """Write a fresh CA, hub certificate, and client certificate to `directory`."""
    ca_key = ec.generate_private_key(ec.SECP256R1())
    hub_key = ec.generate_private_key(ec.SECP256R1())
    client_key = ec.generate_private_key(ec.SECP256R1())
    ca = _cert("test-ca", ca_key, "test-ca", ca_key, ca=True)
    hub = _cert("test-hub", hub_key, "test-ca", ca_key, ca=False)
    client = _cert("test-client", client_key, "test-ca", ca_key, ca=False)
    files = {
        "ca.pem": ca.public_bytes(serialization.Encoding.PEM),
        "hub.pem": hub.public_bytes(serialization.Encoding.PEM),
        "hub.key": _key_pem(hub_key),
        "client.pem": client.public_bytes(serialization.Encoding.PEM),
        "client.key": _key_pem(client_key),
    }
    directory.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (directory / name).write_bytes(data)
    der = hub.public_bytes(serialization.Encoding.DER)
    return Pki(
        ca_file=directory / "ca.pem",
        hub_cert_file=directory / "hub.pem",
        hub_key_file=directory / "hub.key",
        cert_file=directory / "client.pem",
        key_file=directory / "client.key",
        fingerprint=hashlib.sha256(der).hexdigest(),
    )


@dataclass
class FakeDevice:
    """One device as `/device` lists it."""

    id: str
    type: str
    name: str
    zone: int | None = None
    area: int | None = None
    button_group: int | None = None
    serial: int = 1000


@dataclass
class Connection:
    """One client connection and the LEAP bytes that it sent."""

    writer: asyncio.StreamWriter
    received: int = 0
    button_tags: dict[str, str] = field(default_factory=dict)


def default_devices() -> list[FakeDevice]:
    """Return the devices of a small Caséta home."""
    return [
        FakeDevice("1", "SmartBridge", "Smart Bridge"),
        FakeDevice("2", "WallDimmer", "Main Lights", zone=1, area=3),
        FakeDevice("3", "WallSwitch", "Porch", zone=2),
        FakeDevice("4", "Pico3ButtonRaiseLower", "Remote", area=3, button_group=5),
        FakeDevice("5", "CasetaFanSpeedController", "Fan", zone=3),
        FakeDevice("6", "SerenaRollerShade", "Shade", zone=4),
        FakeDevice("7", "WallDimmer", "Unwired"),
    ]


_ZONE_STATUS = re.compile(r"^/zone/(\d+)/status$")
_ZONE_COMMAND = re.compile(r"^/zone/(\d+)/commandprocessor$")
_BUTTON_EVENTS = re.compile(r"^/button/(\d+)/status/event$")


class FakeLeapServer:
    """A Caséta hub on 127.0.0.1 that answers the LEAP requests of pylutron-caseta.

    `command_reply` sets the answer to a zone command: a LEAP status such as
    "201 Created", "drop" to close the connection, or "hang" to send nothing.
    """

    def __init__(self, pki: Pki, devices: list[FakeDevice] | None = None) -> None:
        """Serve the hub certificate in `pki` and ask for a client certificate."""
        self.pki = pki
        self.devices = default_devices() if devices is None else devices
        self.levels: dict[int, int] = {1: 40, 2: 0, 3: 0, 4: 100}
        self.buttons = {"101": 2, "102": 3, "103": 4}
        self.connections: list[Connection] = []
        self.commands: list[tuple[int, dict[str, Any]]] = []
        self.command_reply = "201 Created"
        self.refuse_next = 0
        self.push_during_login: tuple[int, int] | None = None
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        """Listen on a free loopback port."""
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.pki.hub_cert_file, self.pki.hub_key_file)
        context.load_verify_locations(self.pki.ca_file)
        context.verify_mode = ssl.CERT_REQUIRED
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=context)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        """Stop listening and close each connection."""
        for conn in self.connections:
            conn.writer.close()
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 2)

    @property
    def current(self) -> Connection:
        """Return the newest connection."""
        return self.connections[-1]

    def drop(self) -> None:
        """Close the newest connection, as a hub reboot does."""
        self.current.writer.close()

    def push_zone(self, zone: int, level: int) -> None:
        """Send an untagged zone status, as the hub does after a change."""
        self.levels[zone] = level
        self._send(self.current, self._zone_status(zone, None))

    def push_button(self, button_id: str, event: str) -> None:
        """Send a button event on the subscription of that button."""
        conn = self.current
        tag = conn.button_tags[button_id]
        self._send(conn, self._button_status(button_id, event, tag, "ReadResponse"))

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = Connection(writer)
        self.connections.append(conn)
        if self.refuse_next > 0:
            self.refuse_next -= 1
            writer.close()
            return
        try:
            while line := await reader.readline():
                conn.received += len(line)
                if not self._answer(conn, json.loads(line)):
                    break
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    def _answer(self, conn: Connection, msg: dict[str, Any]) -> bool:
        kind = msg["CommuniqueType"]
        tag = msg["Header"]["ClientTag"]
        url = msg["Header"]["Url"]
        if kind == "CreateRequest" and (match := _ZONE_COMMAND.match(url)):
            return self._command(conn, int(match[1]), msg["Body"], tag)
        if kind == "SubscribeRequest" and (match := _BUTTON_EVENTS.match(url)):
            conn.button_tags[match[1]] = tag
            self._send(conn, self._button_status(match[1], "Release", tag, "SubscribeResponse"))
            return True
        if match := _ZONE_STATUS.match(url):
            self._send(conn, self._zone_status(int(match[1]), tag))
            return True
        if url == "/virtualbutton" and self.push_during_login is not None:
            self.push_zone(*self.push_during_login)
        body = self._bodies().get(url)
        if body is None:
            self._send(
                conn,
                {
                    "CommuniqueType": "ExceptionResponse",
                    "Header": {"ClientTag": tag, "StatusCode": "404 NotFound", "Url": url},
                },
            )
            return True
        response = "SubscribeResponse" if kind == "SubscribeRequest" else "ReadResponse"
        self._send(
            conn,
            {
                "CommuniqueType": response,
                "Header": {"ClientTag": tag, "StatusCode": "200 OK", "Url": url},
                "Body": body,
            },
        )
        return True

    def _command(self, conn: Connection, zone: int, body: dict[str, Any], tag: str) -> bool:
        self.commands.append((zone, body))
        if self.command_reply == "drop":
            return False
        if self.command_reply == "hang":
            return True
        header = {"ClientTag": tag, "StatusCode": self.command_reply, "Url": ""}
        self._send(conn, {"CommuniqueType": "CreateResponse", "Header": header})
        if self.command_reply.startswith("2"):
            self.push_zone(zone, body["Command"]["Parameter"][0]["Value"])
        return True

    def _bodies(self) -> dict[str, dict[str, Any]]:
        devices = []
        for d in self.devices:
            device: dict[str, Any] = {
                "href": f"/device/{d.id}",
                "Name": d.name,
                "FullyQualifiedName": ["Home", d.name],
                "DeviceType": d.type,
                "ModelNumber": "TEST-1",
                "SerialNumber": d.serial,
            }
            if d.zone is not None:
                device["LocalZones"] = [{"href": f"/zone/{d.zone}"}]
            if d.area is not None:
                device["AssociatedArea"] = {"href": f"/area/{d.area}"}
            if d.button_group is not None:
                device["ButtonGroups"] = [{"href": f"/buttongroup/{d.button_group}"}]
            devices.append(device)
        buttons = [
            {"href": f"/button/{b}", "Parent": {"href": "/buttongroup/5"}, "ButtonNumber": n}
            for b, n in self.buttons.items()
        ]
        return {
            "/area": {"Areas": [{"href": "/area/3", "Name": "Kitchen"}]},
            "/project": {"Project": {"ProductType": "Lutron Smart Bridge Project"}},
            "/device": {"Devices": devices},
            "/button": {"Buttons": buttons},
            "/virtualbutton": {"VirtualButtons": []},
            "/occupancygroup": {"OccupancyGroups": []},
            "/occupancygroup/status": {"OccupancyGroupStatuses": []},
            "/system/away/1/status": {"AwayStatus": {"EnabledState": "Disabled"}},
            "/server/1/status/ping": {"PingResponse": {"LEAPVersion": LEAP_VERSION}},
        }

    def _zone_status(self, zone: int, tag: str | None) -> dict[str, Any]:
        header: dict[str, Any] = {
            "StatusCode": "200 OK",
            "Url": f"/zone/{zone}/status",
            "MessageBodyType": "OneZoneStatus",
        }
        if tag is not None:
            header["ClientTag"] = tag
        status = {"Zone": {"href": f"/zone/{zone}"}, "Level": self.levels.get(zone, 0)}
        return {"CommuniqueType": "ReadResponse", "Header": header, "Body": {"ZoneStatus": status}}

    @staticmethod
    def _button_status(button_id: str, event: str, tag: str, kind: str) -> dict[str, Any]:
        header = {"ClientTag": tag, "StatusCode": "200 OK", "Url": f"/button/{button_id}"}
        status = {"Button": {"href": f"/button/{button_id}"}, "ButtonEvent": {"EventType": event}}
        return {"CommuniqueType": kind, "Header": header, "Body": {"ButtonStatus": status}}

    @staticmethod
    def _send(conn: Connection, msg: dict[str, Any]) -> None:
        if not conn.writer.is_closing():
            conn.writer.write(json.dumps(msg).encode() + b"\r\n")
