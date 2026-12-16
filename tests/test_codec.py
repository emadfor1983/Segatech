from automind.obd.codec import (
    decode_dtc,
    decode_dtc_response,
    decode_mode01,
    decode_mode06,
    decode_readiness,
    decode_vin,
    encode_dtc,
    encode_dtc_response,
    encode_mode01,
    encode_mode06,
    encode_readiness,
    encode_vin,
)


def test_dtc_roundtrip():
    for code in ("P0455", "P0301", "B1001", "C0035", "U0100"):
        assert decode_dtc(encode_dtc(code)) == code


def test_pid_roundtrip():
    reading = decode_mode01(0x0C, encode_mode01(0x0C, 800))
    assert reading.value == 800
    assert decode_mode01(0x42, encode_mode01(0x42, 14.2)).value == 14.2
    assert decode_mode01(0x05, encode_mode01(0x05, 90)).value == 90
    assert decode_mode01(0x0D, encode_mode01(0x0D, 0)).value == 0


def test_dtc_list_and_vin_and_mode06():
    raw = encode_dtc_response(0x03, ["P0455", "P0457"])
    assert decode_dtc_response(bytes.fromhex(raw), 0x03) == ["P0455", "P0457"]
    assert decode_vin(encode_vin("LBEYFAAB1SX000155")) == "LBEYFAAB1SX000155"
    encoded = encode_mode06([(0xA3, 0x0C, 25, 20)])
    tests = decode_mode06(encoded)
    assert tests[0].cylinder == 2
    assert tests[0].value == 25
    assert tests[0].limit == 20


def test_readiness_marks_evap_incomplete():
    raw = encode_readiness(True, 2, {"أبخرة الوقود": False, "الاختلال": True})
    mil, count, items = decode_readiness(raw)
    assert mil is True
    assert count == 2
    evap = next(item for item in items if item.name_ar == "أبخرة الوقود")
    assert evap.supported is True
    assert evap.complete is False
