import socket
import struct

import pytest

from discord_api_trace import diagnostics


def _dns_a_response(transaction_id, question_name=b"\x07discord\x03com\x00"):
    question = question_name + struct.pack("!HH", 1, 1)
    answer = (
        b"\xc0\x0c"
        + struct.pack("!HHIH", 1, 1, 60, 4)
        + socket.inet_aton("162.159.200.1")
    )
    header = struct.pack("!HHHHHH", transaction_id, 0x81A0, 1, 1, 0, 0)
    return header + question + answer


def test_build_dns_query_sets_edns_and_dnssec_ok_bit():
    query, transaction_id = diagnostics.build_dns_query("discord.com", "HTTPS")

    assert query[:2] == struct.pack("!H", transaction_id)
    assert struct.unpack("!H", query[2:4])[0] == 0x0100
    assert struct.unpack("!H", query[10:12])[0] == 1
    opt_start = len(query) - 11
    assert query[opt_start] == 0
    assert struct.unpack("!H", query[opt_start + 1:opt_start + 3])[0] == 41
    assert struct.unpack("!H", query[opt_start + 3:opt_start + 5])[0] == 1232
    assert struct.unpack("!I", query[opt_start + 5:opt_start + 9])[0] == 0x8000
    assert struct.unpack("!H", query[opt_start + 9:opt_start + 11])[0] == 0
    assert query[-15:-11] == struct.pack("!HH", 65, 1)


def test_build_dns_query_supports_idna_and_rejects_invalid_names():
    query, _ = diagnostics.build_dns_query("münich.example", "AAAA")

    assert b"\x0dxn--mnich-kva" in query
    assert query.endswith(b"\x00\x00\x1c\x00\x01\x00\x00\x29\x04\xd0\x00\x00\x80\x00\x00\x00")

    with pytest.raises(ValueError):
        diagnostics.build_dns_query("bad..example")


def test_parse_dns_response_validates_and_decodes_address_and_dnssec_ad():
    query, transaction_id = diagnostics.build_dns_query("discord.com")
    question_name, cursor = diagnostics._decode_dns_name(query, 12)
    assert question_name == "discord.com"
    packet = _dns_a_response(transaction_id)

    result = diagnostics.parse_dns_response(packet, transaction_id)

    assert result["rcode_name"] == "NOERROR"
    assert result["authenticated_data"] is True
    assert result["answer_count"] == 1
    assert result["answers"][0]["value"] == "162.159.200.1"


def test_parse_dns_response_rejects_a_mismatched_transaction_id():
    packet = _dns_a_response(100)

    with pytest.raises(ValueError, match="transaction ID"):
        diagnostics.parse_dns_response(packet, 101)


def test_probe_dns_server_measures_udp_request_response_rtt():
    class FakeSocket:
        def __init__(self):
            self.query = None

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def settimeout(self, _timeout):
            pass

        def connect(self, _address):
            pass

        def send(self, data):
            self.query = data
            return len(data)

        def recv(self, _size):
            txid = struct.unpack("!H", self.query[:2])[0]
            question_name, cursor = diagnostics._decode_dns_name(self.query, 12)
            question = self.query[12:cursor + 4]
            return struct.pack("!HHHHHH", txid, 0x8180, 1, 0, 0, 0) + question

    result = diagnostics.probe_dns_server(
        "1.1.1.1", "discord.com", transport="udp",
        socket_factory=lambda *_args: FakeSocket(),
    )

    assert result["status"] == "up"
    assert result["transport"] == "dns_udp"
    assert result["server"] == "1.1.1.1"
    assert result["rcode_name"] == "NOERROR"
    assert result["rtt_ms"] >= 0


def test_parse_stun_response_decodes_xor_mapped_ipv4_address():
    transaction_id = bytes(range(12))
    ip_bytes = socket.inet_aton("203.0.113.8")
    cookie = struct.pack("!I", diagnostics.STUN_COOKIE)
    xor_address = bytes(left ^ right for left, right in zip(ip_bytes, cookie))
    xor_port = 54321 ^ (diagnostics.STUN_COOKIE >> 16)
    attribute = (
        struct.pack("!HHBBH", 0x0020, 8, 0, 1, xor_port)
        + xor_address
    )
    packet = struct.pack("!HHI12s", 0x0101, len(attribute), diagnostics.STUN_COOKIE, transaction_id) + attribute

    result = diagnostics.parse_stun_response(packet, transaction_id)

    assert result == {"mapped_address": "203.0.113.8", "mapped_port": 54321}


def test_parse_stun_response_rejects_wrong_transaction_id():
    transaction_id = b"a" * 12
    packet = struct.pack("!HHI12s", 0x0101, 0, diagnostics.STUN_COOKIE, b"b" * 12)

    with pytest.raises(ValueError, match="transaction ID"):
        diagnostics.parse_stun_response(packet, transaction_id)


def test_dns_over_https_uses_http2_and_returns_dns_answer_metadata():
    class FakeResponse:
        status_code = 200
        http_version = "HTTP/2"

        def raise_for_status(self):
            pass

        def json(self):
            return {
                "Status": 0,
                "AD": True,
                "Answer": [{"name": "discord.com.", "type": 1, "TTL": 60, "data": "162.159.200.1"}],
            }

    class FakeClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def get(self, *_args, **_kwargs):
            return FakeResponse()

    result = diagnostics.probe_dns_over_https(
        "https://cloudflare-dns.com/dns-query", "Cloudflare DoH", "discord.com",
        client_factory=FakeClient,
    )

    assert result["status"] == "up"
    assert result["transport"] == "dns_over_https"
    assert result["http_version"] == "HTTP/2"
    assert result["dnssec_ad"] is True
    assert result["answer_count"] == 1


def test_dns_over_https_rejects_non_https_endpoint():
    with pytest.raises(ValueError, match="HTTPS"):
        diagnostics.probe_dns_over_https("http://resolver.example/dns-query", "test", "discord.com")


@pytest.mark.parametrize("record_type", [64, 65])
def test_svcb_https_parser_detects_published_ech_configuration(record_type):
    transaction_id = 321
    question_name = b"\x07discord\x03com\x00"
    question = question_name + struct.pack("!HH", record_type, 1)
    ech_config = b"\xfe\x0dpublic-ech-config"
    rdata = (
        struct.pack("!H", 1) + b"\x00"
        + struct.pack("!HH", 5, len(ech_config)) + ech_config
    )
    answer = b"\xc0\x0c" + struct.pack("!HHIH", record_type, 1, 60, len(rdata)) + rdata
    packet = struct.pack("!HHHHHH", transaction_id, 0x8180, 1, 1, 0, 0) + question + answer

    result = diagnostics.parse_dns_response(packet, transaction_id)

    binding = result["answers"][0]["service_binding"]
    assert binding["priority"] == 1
    assert binding["ech_config_present"] is True
    assert binding["parameters"][0]["name"] == "ech"


def test_svcb_https_parser_rejects_unordered_or_duplicate_parameters():
    packet = (
        struct.pack("!H", 1) + b"\x00"
        + struct.pack("!HH", 5, 1) + b"x"
        + struct.pack("!HH", 3, 2) + struct.pack("!H", 443)
    )

    with pytest.raises(ValueError, match="duplicated or unordered"):
        diagnostics._parse_svcb_rdata(packet, 0, len(packet))


def test_doq_query_uses_zero_dns_id_and_length_prefix():
    frame = diagnostics.build_doq_query("discord.com", "HTTPS")

    length = struct.unpack("!H", frame[:2])[0]
    assert length == len(frame) - 2
    assert frame[2:4] == b"\x00\x00"
    assert frame[-15:-11] == struct.pack("!HH", 65, 1)
