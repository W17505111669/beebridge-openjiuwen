"""Versioned desktop accessibility policy. No Windows imports or code loading."""
import re
import struct
import unicodedata


NATIVE_POLICY = "win-uia-grid-v2"


def declared_units(text):
    """Shared non-converting grammar for caption association and ledger binding."""
    text=" ".join(unicodedata.normalize("NFKC",text).casefold().split())
    return set(re.findall(
        r"(?<![a-z])(?:mg|kg|g|lb|lbs|oz|ml|cl|l|m|mm|km|cm|hr|usd|eur|jpy|gbp|cny|rmb|cad|aud|inr|hkd)(?![a-z])"
        r"|[$€£¥₹%]|(?:毫克|千克|公斤|克|毫升|升|千米|厘米|毫米|米|美元|欧元|日元|人民币|元)(?=[)）\] :：]|$)",text))

# Microsoft Learn, "What's new in accessibility in .NET Framework", through 4.8.
# No user input, assembly binding, runtime activation or external configuration.
_ACCESSIBILITY = (
    b'<configuration><runtime><AppContextSwitchOverrides value="'
    b'Switch.UseLegacyAccessibilityFeatures=false;'
    b'Switch.UseLegacyAccessibilityFeatures.2=false;'
    b'Switch.UseLegacyAccessibilityFeatures.3=false'
    b'"/></runtime></configuration>'
)


def _metadata(image: bytes) -> bytes:
    """PE and CLI headers (ECMA-335 II.25). Read bounded bytes, never load an assembly."""
    pe, = struct.unpack_from("<I", image, 60)
    magic, machine, count, size, flags, fmt = struct.unpack_from("<4sHH12xHHH", image, pe)
    if (image[:2] != b"MZ" or magic != b"PE\0\0" or not 1 <= count <= 96
            or (machine, fmt, size) not in ((0x14C, 0x10B, 224), (0x8664, 0x20B, 240))
            or flags & 0x2002 != 2):
        return b""
    sections = pe + 24 + size
    if struct.unpack_from("<I", image, sections - 132)[0] != 16:
        return b""

    def region(rva, length):
        for i in range(count):
            virtual, address, raw, start = struct.unpack_from("<IIII", image, sections + 40 * i + 8)
            offset = rva - address
            if 0 <= offset < offset + length <= min(virtual, raw):
                data = image[start + offset:start + offset + length]
                if len(data) == length:
                    return data
        return b""

    clr, size = struct.unpack_from("<II", image, sections - 16)
    if size != 72:
        return b""
    length, rva, count_bytes, flags = struct.unpack_from("<I4xIII", region(clr, size))
    if length != 72 or flags & 0x11 != 1:  # IL-only, no native entry point
        return b""
    return region(rva, count_bytes)


def _declared_legacy_target(blob: bytes) -> bool:
    # TargetFrameworkAttribute has a fixed string and zero or one named
    # FrameworkDisplayName property (ECMA-335 II.23.3). No arbitrary XML.
    if blob.count(b".NETFramework,Version=") != 1:
        return False
    target = re.search(rb"\x01\x00(?:\x1a\.NETFramework,Version=v4\.[0567]|"
                       rb"\x1c\.NETFramework,Version=v4\.[567]\.[12])", blob)
    if not target or target.start() == 0:
        return False
    tail = target.end()
    named = b"\x01\x00\x54\x0e\x14FrameworkDisplayName"
    if blob.startswith(named, tail):
        tail += len(named)
        if tail >= len(blob):
            return False
        tail += 1 + blob[tail]
    elif blob.startswith(b"\0\0", tail):
        tail += 2
    else:
        return False
    return tail <= len(blob) and tail - target.start() == blob[target.start() - 1] < 128


def _default_winforms(tables: bytes, names: bytes, blob: bytes) -> bool:
    """Conservative fallback for csc builds without a TargetFrameworkAttribute.

    Only support the small-index #~ format. Require actual CLR4 AssemblyRef
    rows for both framework libraries, then a TypeRef to the WinForms Form
    from that assembly. Strings in resources or other heaps are insufficient.
    """
    if any(b"\0" + key + b"\0" in names for key in (b"netstandard", b"System.Runtime",
           b"System.Private.CoreLib", b"System.Windows.Forms.Primitives")):
        return False
    if tables[:8] != b"\0\0\0\0\x02\0\0\x01":
        return False
    valid, = struct.unpack_from("<Q", tables, 8)
    if valid >> 45:
        return False
    rows = [0] * 45
    pos = 24
    for i in range(45):
        if valid & (1 << i):
            rows[i], = struct.unpack_from("<I", tables, pos)
            pos += 4
    # The largest coded index reserves 5 tag bits. Reject wider indexes.
    if (max(rows) >= 1 << 11 or rows[0] != 1 or rows[32] != 1
            or rows[35] < 2 or not rows[2] or not rows[6]):
        return False
    # ECMA-335 II.22, II.24.2.6. Sizes of metadata rows 0x00–0x22 when
    # all indexes are two bytes. AssemblyRef (0x23) follows these tables.
    widths = (10, 6, 14, 2, 6, 2, 14, 2, 6, 4, 6, 6, 6, 4, 6, 8, 6, 2,
              4, 2, 6, 4, 2, 6, 6, 6, 2, 2, 8, 6, 8, 4, 22, 4, 12)
    start = pos + sum(n * size for n, size in zip(rows[:35], widths, strict=True))
    refs = {}
    for i in range(rows[35]):
        major, minor, build, patch, flags, token, name, culture, hash_index = struct.unpack_from(
            "<HHHHIHHHH", tables, start + i * 20)
        key = names[name:names.index(b"\0", name)]
        if key in (b"System.Windows.Forms", b"mscorlib"):
            if (key in refs or (major, minor, build, patch) != (4, 0, 0, 0)
                    or flags or culture or hash_index
                    or blob[token:token + 9] != b"\x08\xb7\x7a\x5c\x56\x19\x34\xe0\x89"):
                return False
            refs[key] = i + 1
    if len(refs) != 2:
        return False
    winforms = refs[b"System.Windows.Forms"] * 4 + 2  # ResolutionScope AssemblyRef
    for i in range(rows[1]):
        scope, name, namespace = struct.unpack_from("<HHH", tables, pos + widths[0] + i * 6)
        if (scope == winforms and names.startswith(b"Form\0", name)
                and names.startswith(b"System.Windows.Forms\0", namespace)):
            return True
    return False


def accessibility_config(image: bytes) -> bytes | None:
    """Opt in only for CLR4 WinForms targeting an older .NET Framework version."""
    try:
        data = _metadata(image)
        if (not data.startswith(b"BSJB") or data[12:28] != b"\x0c\0\0\0v4.0.30319\0\0"):
            return None
        n, = struct.unpack_from("<H", data, 30)
        if not 1 <= n <= 16:
            return None
        streams = {}
        pos = 32
        for _ in range(n):
            offset, size = struct.unpack_from("<II", data, pos)
            end = data.index(b"\0", pos + 8, pos + 40)
            name = data[pos + 8:end]
            if name in streams or offset + size > len(data):
                return None
            streams[name] = offset, offset + size
            pos = (end + 4) & ~3
        for start, end in sorted(streams.values()):
            if start < pos or start % 4:
                return None
            pos = end
        names = data[slice(*streams[b"#Strings"])]
        blob = data[slice(*streams[b"#Blob"])]
        if not all(key in names for key in (b"\0System.Windows.Forms\0", b"\0mscorlib\0")):
            return None
        if b".NETCoreApp" in blob or b".NETStandard" in blob:
            return None
        if b"\0TargetFrameworkAttribute\0" in names:
            return _ACCESSIBILITY if _declared_legacy_target(blob) else None
        if (b",Version=v" not in blob
                and _default_winforms(data[slice(*streams[b"#~"])], names, blob)):
            return _ACCESSIBILITY
    except (struct.error, ValueError, KeyError, OverflowError):
        return None
    return None
