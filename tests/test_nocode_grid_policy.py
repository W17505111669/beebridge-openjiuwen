"""Only a standalone, legacy, managed WinForms image opts into UIA features."""
import os
import struct
import xml.etree.ElementTree as ET

import pytest


def _metadata_image(version=b"4.5", machine=0x14C, *, display=False):
    # Compact inert PE fixture. Contains the directories needed by the probe,
    # no executable instructions and no dependencies on a specific client.
    image = bytearray(1536)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 60, 0x80)
    pe32 = machine == 0x14C
    size = 224 if pe32 else 240
    struct.pack_into("<4sHH12xHHH", image, 0x80, b"PE\0\0", machine, 1, size, 2,
                     0x10B if pe32 else 0x20B)
    struct.pack_into("<I", image, 0x98 + size - 132, 16)
    struct.pack_into("<II", image, 0x98 + size - 16, 0x2000, 72)
    struct.pack_into("<8sIIII", image, 0x98 + size, b".text", 1024, 0x2000, 1024, 512)
    struct.pack_into("<IHHIIII", image, 512, 72, 2, 5, 0x2080, 512, 1, 0x06000001)
    struct.pack_into("<4sHHII12s", image, 640, b"BSJB", 1, 1, 0, 12, b"v4.0.30319")
    strings = b"\0System.Windows.Forms\0mscorlib\0TargetFrameworkAttribute\0"
    target = b".NETFramework,Version=v" + version
    attr = b"\x01\0" + bytes([len(target)]) + target
    if display:
        name = b".NET Framework " + version
        attr += b"\x01\0\x54\x0e\x14FrameworkDisplayName" + bytes([len(name)]) + name
    else:
        attr += b"\0\0"
    blob = b"\0" + bytes([len(attr)]) + attr
    struct.pack_into("<HHII12sII8s", image, 668, 0, 2, 96, len(strings), b"#Strings",
                     256, len(blob), b"#Blob")
    image[736:736 + len(strings)] = strings
    image[896:896 + len(blob)] = blob
    return bytes(image)


@pytest.mark.parametrize("machine", [0x14C, 0x8664])
@pytest.mark.parametrize("version", [b"4.0", b"4.5", b"4.6", b"4.7.2"])
@pytest.mark.parametrize("display", [True, False])
def test_older_winforms_uses_only_documented_accessibility_settings(machine, version, display):
    from packages.openjiuwen_legacy_mcp.nocode_grid import accessibility_config

    config = ET.fromstring(accessibility_config(_metadata_image(version, machine, display=display)))
    assert [e.tag for e in config.iter()] == ["configuration", "runtime", "AppContextSwitchOverrides"]
    child = config.find("runtime/AppContextSwitchOverrides")
    assert child.attrib.keys() == {"value"}
    assert child.attrib["value"].split(";") == [
        "Switch.UseLegacyAccessibilityFeatures=false",
        "Switch.UseLegacyAccessibilityFeatures.2=false",
        "Switch.UseLegacyAccessibilityFeatures.3=false",
    ]


@pytest.mark.parametrize("image", [
    b"", b"MZ", _metadata_image()[:1030], _metadata_image(b"4.8"), _metadata_image(b"4.8.1"),
    _metadata_image(b"4.3"), _metadata_image(b"4.7.3"),
    _metadata_image(display=True).replace(b"FrameworkDisplayName", b"UnknownAttributeName"),
    _metadata_image(display=True).replace(b"\x14FrameworkDisplayName", b"\x15FrameworkDisplayName"),
    _metadata_image(display=True).replace(b"\x12.NET Framework", b"\x42.NET Framework"),
    _metadata_image(b"4.8", display=True),
    _metadata_image(b"4.5").replace(b"v4.0.30319", b"v2.0.50727"),
    _metadata_image().replace(b"System.Windows.Forms", b"Other.Library.System"),
    _metadata_image().replace(b".NETFramework", b".NETCoreApp__"),
    _metadata_image().replace(b"BSJB", b"xxxx"),
    _metadata_image().replace(b"PE\0\0", b"Fake"),
    _metadata_image().replace(b"mscorlib", b"abcdefgh"),
    _metadata_image().replace(b"#Blob", b"xxxxx"),
    _metadata_image().replace(b"#Strings", b"xxxxxxxx") + b"#Strings\0System.Windows.Forms\0",
])
def test_unrelated_or_incomplete_images_never_get_a_config(image):
    from packages.openjiuwen_legacy_mcp.nocode_grid import accessibility_config

    assert accessibility_config(image) is None


def _default_target(*, token=bytes.fromhex("b77a5c561934e089"), version=4,
                    name=b"Form", scope=6, extra=b"", heap_sizes=0):
    """An inert small-index CLR image with the default compiler target."""
    data = bytearray(_metadata_image())
    names = b"\0System.Windows.Forms\0mscorlib\0" + name + b"\0" + extra
    blob = b"\0\x08" + token
    mask = sum(1 << index for index in (0, 1, 2, 6, 32, 35))
    tables = struct.pack("<IBBBBQQ6I", 0, 2, 0, heap_sizes, 1, mask, 0, 1, 1, 2, 1, 1, 2)
    tables += bytes(10) + struct.pack("<HHH", scope, names.index(name + b"\0"), 1)
    tables += bytes(28 + 14 + 22)
    for assembly in (b"System.Windows.Forms", b"mscorlib"):
        tables += struct.pack("<HHHHIHHHH", version, 0, 0, 0, 0, 1, names.index(assembly), 0, 0)
    struct.pack_into("<HHII12sII8sII4s", data, 668, 0, 3, 96, len(names), b"#Strings",
                     256, len(blob), b"#Blob", 320, len(tables), b"#~")
    for pos, stream in ((736, names), (896, blob), (960, tables)):
        data[pos:pos + len(stream)] = stream
    return bytes(data)


def test_default_csc_target_requires_clr4_mscorlib_and_winforms_form_reference():
    from packages.openjiuwen_legacy_mcp.nocode_grid import accessibility_config

    assert accessibility_config(_default_target()) == accessibility_config(_metadata_image())
    for options in (dict(token=b"nonmatch"), dict(version=2), dict(name=b"Button"),
                    dict(scope=10), dict(heap_sizes=1), dict(extra=b"TargetFrameworkAttribute\0"),
                    dict(extra=b"System.Private.CoreLib\0"), dict(extra=b"System.Runtime\0"),
                    dict(extra=b"netstandard\0"), dict(extra=b"System.Windows.Forms.Primitives\0")):
        assert accessibility_config(_default_target(**options)) is None


@pytest.mark.skipif(os.name != "nt", reason="Win32 sharing and junction rules")
def test_generated_file_is_locked_and_tampering_blocks_reuse(tmp_path, monkeypatch):
    from packages.openjiuwen_legacy_mcp.nocode_windows import _locked_config

    exe = tmp_path / "client.exe"
    image = _metadata_image()
    exe.write_bytes(image)
    config = tmp_path / "client.exe.config"
    with _locked_config(exe, image, new=True) as path:
        assert path == config and path.is_file()
        baseline = config.read_bytes()
        with pytest.raises(PermissionError):
            config.write_bytes(b"changed")
        with pytest.raises(PermissionError):
            config.unlink()
    assert exe.read_bytes() == image and config.read_bytes() == baseline
    with _locked_config(exe, image, new=False):
        assert config.read_bytes() == baseline
    for bad in (b"changed", baseline + b"\n", b""):
        config.write_bytes(bad)
        with pytest.raises((OSError, RuntimeError)), _locked_config(exe, image, new=False):
            pytest.fail("mismatched configuration was accepted")
        with pytest.raises((OSError, RuntimeError)), _locked_config(exe, image, new=True):
            pytest.fail("pre-existing configuration was replaced")
        assert config.read_bytes() == bad
    config.unlink()
    with pytest.raises((OSError, RuntimeError)), _locked_config(exe, image, new=False):
        pytest.fail("deleted configuration was silently regenerated")
    assert not config.exists()
    with _locked_config(exe, b"native", new=True) as path:
        assert path is None and not config.exists()
    sibling = tmp_path / "sibling"
    sibling.write_bytes(baseline)
    try:
        config.hardlink_to(sibling)
    except PermissionError:
        # Some test sandboxes disallow link creation. Emulate only the link
        # count reported by Windows, leaving the actual file and lock intact.
        import win32file
        query = win32file.GetFileInformationByHandle

        def linked(handle):
            info = list(query(handle))
            info[7] = 2
            return info

        config.write_bytes(baseline)
        monkeypatch.setattr(win32file, "GetFileInformationByHandle", linked)
    with pytest.raises((OSError, RuntimeError)), _locked_config(exe, image, new=False):
        pytest.fail("hard links are not private files")
