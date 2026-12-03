"""
Pure-Python ISO/IEC 18004 QR Code SVG Generator (Versions 1-10, Error Correction Level M, Byte Mode).
Zero external dependencies so QR codes render completely offline in Settings.
"""

from typing import List, Tuple

# GF(256) log/antilog tables with primitive polynomial x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_GF_EXP: List[int] = [0] * 512
_GF_LOG: List[int] = [0] * 256

def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]

_init_gf()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        # Multiply poly by (x - alpha^i), which in GF(2^m) is (x + alpha^i)
        next_poly = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coef in enumerate(poly):
            next_poly[j] ^= coef
            next_poly[j + 1] ^= _gf_mul(coef, root)
        poly = next_poly
    return poly


def _rs_encode(data: List[int], ec_count: int) -> List[int]:
    gen = _rs_generator_poly(ec_count)
    res = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = res[i]
        if coef != 0:
            for j in range(1, len(gen)):
                res[i + j] ^= _gf_mul(gen[j], coef)
    return res[len(data):]


# Error Correction Level M block specs for Versions 1..10:
# version: (total_codewords, ec_per_block, [(num_blocks, data_cw_per_block), ...], alignment_coords)
_VERSION_SPECS_M = {
    1:  (26,  10, [(1, 16)], []),
    2:  (44,  16, [(1, 28)], [6, 18]),
    3:  (70,  26, [(1, 44)], [6, 22]),
    4:  (100, 18, [(2, 32)], [6, 26]),
    5:  (134, 24, [(2, 43)], [6, 30]),
    6:  (172, 16, [(4, 27)], [6, 34]),
    7:  (196, 18, [(4, 31)], [6, 22, 38]),
    8:  (242, 22, [(2, 38), (2, 39)], [6, 24, 42]),
    9:  (292, 22, [(3, 36), (2, 37)], [6, 26, 46]),
    10: (346, 26, [(4, 43), (1, 44)], [6, 28, 50]),
}


def _choose_version(payload_len: int) -> int:
    for ver in range(1, 11):
        total_cw, ec_per_block, groups, _ = _VERSION_SPECS_M[ver]
        data_cw = sum(n * d for n, d in groups)
        cc_bits = 8 if ver < 10 else 16
        max_bytes = (data_cw * 8 - 4 - cc_bits) // 8
        if payload_len <= max_bytes:
            return ver
    raise ValueError(f"QR payload too long ({payload_len} bytes; max 213 bytes for V10-M)")


def _encode_data_codewords(raw: bytes, version: int) -> List[int]:
    _, _, groups, _ = _VERSION_SPECS_M[version]
    data_cw_total = sum(n * d for n, d in groups)
    cc_bits = 8 if version < 10 else 16

    bits: List[int] = []

    def _push_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    # Mode: Byte (0100)
    _push_bits(0b0100, 4)
    _push_bits(len(raw), cc_bits)
    for b in raw:
        _push_bits(b, 8)

    capacity_bits = data_cw_total * 8
    # Terminator (up to 4 zeros)
    term_len = min(4, capacity_bits - len(bits))
    bits.extend([0] * term_len)

    # Pad to byte boundary
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords: List[int] = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for bit in bits[i:i + 8]:
            byte_val = (byte_val << 1) | bit
        codewords.append(byte_val)

    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(codewords) < data_cw_total:
        codewords.append(pad_bytes[idx & 1])
        idx += 1

    return codewords


def _interleave_blocks(data_cw: List[int], version: int) -> List[int]:
    _, ec_per_block, groups, _ = _VERSION_SPECS_M[version]
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    pos = 0
    for count, block_data_len in groups:
        for _ in range(count):
            blk = data_cw[pos:pos + block_data_len]
            pos += block_data_len
            data_blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_per_block))

    out: List[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                out.append(blk[i])
    for i in range(ec_per_block):
        for ec in ec_blocks:
            out.append(ec[i])
    return out


def _bch_format_bits(mask: int) -> int:
    # EC Level M = 00
    data = (0b00 << 3) | mask
    rem = data << 10
    gen = 0x537
    for i in range(14, 9, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 10)
    return ((data << 10) | rem) ^ 0x5412


def _bch_version_bits(version: int) -> int:
    rem = version << 12
    gen = 0x1F25
    for i in range(17, 11, -1):
        if (rem >> i) & 1:
            rem ^= gen << (i - 12)
    return (version << 12) | rem


def _build_base_matrix(version: int) -> Tuple[List[List[int]], List[List[bool]]]:
    size = version * 4 + 17
    # -1 = unset, 0 = light, 1 = dark
    mat = [[-1] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def _set(r: int, c: int, val: int) -> None:
        if 0 <= r < size and 0 <= c < size:
            mat[r][c] = val
            func[r][c] = True

    def _finder(r0: int, c0: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    _set(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    _set(r, c, 1)
                else:
                    _set(r, c, 0)

    _finder(0, 0)
    _finder(0, size - 7)
    _finder(size - 7, 0)

    # Timing patterns
    for i in range(8, size - 8):
        bit = 1 if (i % 2 == 0) else 0
        if not func[6][i]:
            _set(6, i, bit)
        if not func[i][6]:
            _set(i, 6, bit)

    # Alignment patterns (skip only the 3 finder corners, NOT timing-line intersections on V7+)
    coords = _VERSION_SPECS_M[version][3]
    if coords:
        first_c, last_c = coords[0], coords[-1]
        finder_corners = {(first_c, first_c), (first_c, last_c), (last_c, first_c)}
        for r_c in coords:
            for c_c in coords:
                if (r_c, c_c) in finder_corners:
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                        _set(r_c + dr, c_c + dc, val)

    # Dark module
    _set(4 * version + 9, 8, 1)

    # Reserve format info areas (will be written after mask selection)
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True

    # Version info areas for version >= 7
    if version >= 7:
        vbits = _bch_version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            a = size - 11 + (i % 3)
            b = i // 3
            _set(a, b, bit)
            _set(b, a, bit)

    return mat, func


def _place_codewords(mat: List[List[int]], func: List[List[bool]], all_cw: List[int]) -> None:
    size = len(mat)
    bits: List[int] = []
    for cw in all_cw:
        for shift in range(7, -1, -1):
            bits.append((cw >> shift) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for r in row_range:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    mat[r][c] = bits[bit_idx] if bit_idx < len(bits) else 0
                    bit_idx += 1
        upward = not upward
        col -= 2


def _mask_cond(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _write_format_info(mat: List[List[int]], mask: int) -> None:
    size = len(mat)
    fbits = _bch_format_bits(mask)
    for i in range(15):
        # ISO/IEC 18004 writes format bits MSB (bit 14) to LSB (bit 0)
        bit = (fbits >> (14 - i)) & 1
        # Copy 1: top-left around finder (skipping timing pattern row/col 6)
        if i < 6:
            mat[8][i] = bit
        elif i == 6:
            mat[8][7] = bit
        elif i == 7:
            mat[8][8] = bit
        elif i == 8:
            mat[7][8] = bit
        else:
            mat[14 - i][8] = bit
        # Copy 2: bottom-left col 8 (7 bits: size-1..size-7, preserving dark module at size-8) & top-right row 8 (8 bits)
        if i < 7:
            mat[size - 1 - i][8] = bit
        else:
            mat[8][size - 15 + i] = bit


def _penalty_score(mat: List[List[int]]) -> int:
    size = len(mat)
    score = 0

    # Rule 1: 5+ consecutive same-color modules in row or column
    for r in range(size):
        run_color = mat[r][0]
        run_len = 1
        for c in range(1, size):
            if mat[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = mat[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for c in range(size):
        run_color = mat[0][c]
        run_len = 1
        for r in range(1, size):
            if mat[r][c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = mat[r][c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    # Rule 2: 2x2 same-color blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = mat[r][c]
            if mat[r][c + 1] == v and mat[r + 1][c] == v and mat[r + 1][c + 1] == v:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns
    p1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    p2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(size):
        row = mat[r]
        for c in range(size - 10):
            seg = tuple(row[c:c + 11])
            if seg == p1 or seg == p2:
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(mat[r + k][c] for k in range(11))
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: dark/light balance
    dark = sum(sum(1 for v in row if v == 1) for row in mat)
    total = size * size
    pct = (dark * 100) / total
    k = min(abs(int(pct // 5) * 5 - 50), abs((int(pct // 5) + 1) * 5 - 50)) // 5
    score += k * 10

    return score


def encode_qr_matrix(data: str) -> List[List[int]]:
    """Encodes a UTF-8 string into a QR Code boolean/int matrix (1=dark, 0=light)."""
    raw = str(data).encode("utf-8")
    version = _choose_version(len(raw))
    data_cw = _encode_data_codewords(raw, version)
    all_cw = _interleave_blocks(data_cw, version)

    base_mat, func = _build_base_matrix(version)
    _place_codewords(base_mat, func, all_cw)

    size = len(base_mat)
    best_mat = None
    best_score = None

    for mask in range(8):
        cand = [row[:] for row in base_mat]
        for r in range(size):
            for c in range(size):
                if not func[r][c] and _mask_cond(mask, r, c):
                    cand[r][c] ^= 1
        _write_format_info(cand, mask)
        sc = _penalty_score(cand)
        if best_score is None or sc < best_score:
            best_score = sc
            best_mat = cand

    return best_mat if best_mat is not None else base_mat


def generate_qr_svg(
    data: str,
    border: int = 4,
    dark_color: str = "#0b0f19",
    light_color: str = "#ffffff",
) -> str:
    """
    Generates a self-contained crisp inline SVG QR code for `data`.
    Contains no external URLs or CDN references.
    """
    mat = encode_qr_matrix(data)
    size = len(mat)
    b = max(0, int(border))
    full = size + b * 2

    parts: List[str] = []
    for r, row in enumerate(mat):
        y = r + b
        c = 0
        while c < size:
            if row[c] == 1:
                start = c
                while c < size and row[c] == 1:
                    c += 1
                width = c - start
                parts.append(f"M{start + b},{y}h{width}v1h-{width}z")
            else:
                c += 1

    path_d = "".join(parts)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {full} {full}" '
        f'width="100%" height="100%" style="display:block;" '
        f'shape-rendering="crispEdges" role="img" aria-label="Companion Deck QR Code">'
        f'<rect width="{full}" height="{full}" fill="{light_color}"/>'
        f'<path d="{path_d}" fill="{dark_color}"/>'
        f'</svg>'
    )
