"""Ánh xạ 63 tỉnh/thành cũ -> 34 mới theo Nghị quyết 202/2025/QH15."""
import re
import unicodedata

MERGED = {  # tên mới: các tỉnh/thành cũ được gộp
    "Tuyên Quang": ["Hà Giang", "Tuyên Quang"],
    "Lào Cai": ["Yên Bái", "Lào Cai"],
    "Thái Nguyên": ["Bắc Kạn", "Thái Nguyên"],
    "Phú Thọ": ["Vĩnh Phúc", "Hòa Bình", "Phú Thọ"],
    "Bắc Ninh": ["Bắc Giang", "Bắc Ninh"],
    "Hưng Yên": ["Thái Bình", "Hưng Yên"],
    "Hải Phòng": ["Hải Phòng", "Hải Dương"],
    "Ninh Bình": ["Hà Nam", "Nam Định", "Ninh Bình"],
    "Quảng Trị": ["Quảng Bình", "Quảng Trị"],
    "Đà Nẵng": ["Đà Nẵng", "Quảng Nam"],
    "Quảng Ngãi": ["Kon Tum", "Quảng Ngãi"],
    "Gia Lai": ["Bình Định", "Gia Lai"],
    "Khánh Hòa": ["Ninh Thuận", "Khánh Hòa"],
    "Lâm Đồng": ["Đắk Nông", "Bình Thuận", "Lâm Đồng"],
    "Đắk Lắk": ["Phú Yên", "Đắk Lắk"],
    "Hồ Chí Minh": ["Hồ Chí Minh", "Bà Rịa - Vũng Tàu", "Bình Dương"],
    "Đồng Nai": ["Bình Phước", "Đồng Nai"],
    "Tây Ninh": ["Long An", "Tây Ninh"],
    "Cần Thơ": ["Cần Thơ", "Sóc Trăng", "Hậu Giang"],
    "Vĩnh Long": ["Bến Tre", "Trà Vinh", "Vĩnh Long"],
    "Đồng Tháp": ["Tiền Giang", "Đồng Tháp"],
    "Cà Mau": ["Bạc Liêu", "Cà Mau"],
    "An Giang": ["Kiên Giang", "An Giang"],
}
UNCHANGED = ["Cao Bằng", "Điện Biên", "Hà Tĩnh", "Lai Châu", "Lạng Sơn", "Nghệ An",
             "Quảng Ninh", "Thanh Hóa", "Sơn La", "Hà Nội", "Huế"]
PROVINCES = {**MERGED, **{name: [name] for name in UNCHANGED}}

ALIASES = {"HCM": "Hồ Chí Minh", "Sài Gòn": "Hồ Chí Minh",
           "Thừa Thiên Huế": "Huế", "BRVT": "Bà Rịa - Vũng Tàu"}


def _key(text):
    """Chuẩn hoá: bỏ dấu, chữ thường, bỏ tiền tố 'tỉnh' / 'TP'."""
    text = unicodedata.normalize("NFD", text.lower().replace("đ", "d"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", " ", text).strip()
    return re.sub(r"^(tinh|thanh pho|tp)\s+", "", text).replace(" ", "")


_OLD = {_key(old): (old, new) for new, olds in PROVINCES.items() for old in olds}
_OLD.update({_key(alias): _OLD[_key(name)] for alias, name in ALIASES.items()})


def convert(address):
    """Đổi phần tỉnh (đoạn cuối, sau dấu phẩy) của địa chỉ. None nếu không nhận ra."""
    parts = [p.strip() for p in address.split(",") if p.strip()]
    if parts and _key(parts[-1]) == "vietnam":
        parts.pop()
    if not parts or _key(parts[-1]) not in _OLD:
        return None
    old, new = _OLD[_key(parts[-1])]
    return {"old_province": old, "new_province": new,
            "changed": old != new, "merged_from": PROVINCES[new]}
