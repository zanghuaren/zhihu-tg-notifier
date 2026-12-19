from __future__ import annotations

import hashlib
import secrets
import string
import time
import uuid
from dataclasses import dataclass

_OAID_ALPHABET = string.ascii_letters + string.digits

WEBVIEW_CHROME_VERSIONS: tuple[str, ...] = (
    "120.0.6099.144",
    "122.0.6261.119",
    "124.0.6367.179",
    "126.0.6478.134",
    "128.0.6613.127",
)


@dataclass(frozen=True, slots=True)
class DeviceModelSpec:
    """C2 hardware & ROM specification for a real domestic Android phone model."""

    brand: str
    manufacturer: str
    model: str
    marketing_name: str
    device_name: str
    os_release: str
    sdk: int
    build_id: str
    width: int
    height: int
    cpu_freq_khz: int
    ram_options_gb: tuple[int, ...] = (8, 12)
    rom_options_gb: tuple[int, ...] = (256, 512)


# 24 real domestic Android 12-14 models (Xiaomi, Redmi, vivo, OPPO, HUAWEI, HONOR, OnePlus, realme, Samsung)
# Hardware codenames, build IDs, resolutions, and SoC frequencies are internally coherent per device.
DEVICE_MODELS: dict[str, DeviceModelSpec] = {
    "M2104K10AC": DeviceModelSpec(
        brand="Redmi",
        manufacturer="Xiaomi",
        model="M2104K10AC",
        marketing_name="Redmi Note 10 Pro",
        device_name="chopin",
        os_release="13",
        sdk=33,
        build_id="TP1A.220624.014",
        width=1080,
        height=2400,
        cpu_freq_khz=2600000,
        ram_options_gb=(6, 8),
        rom_options_gb=(128, 256),
    ),
    "2206123SC": DeviceModelSpec(
        brand="Redmi",
        manufacturer="Xiaomi",
        model="2206123SC",
        marketing_name="Redmi K50",
        device_name="xaga",
        os_release="12",
        sdk=31,
        build_id="SP1A.210812.016",
        width=1080,
        height=2400,
        cpu_freq_khz=2850000,
        ram_options_gb=(8, 12),
        rom_options_gb=(128, 256),
    ),
    "23013RK75C": DeviceModelSpec(
        brand="Redmi",
        manufacturer="Xiaomi",
        model="23013RK75C",
        marketing_name="Redmi K60",
        device_name="mondrian",
        os_release="13",
        sdk=33,
        build_id="TP1A.220624.014",
        width=1440,
        height=3200,
        cpu_freq_khz=3000000,
        ram_options_gb=(8, 12, 16),
        rom_options_gb=(256, 512),
    ),
    "2210132C": DeviceModelSpec(
        brand="Redmi",
        manufacturer="Xiaomi",
        model="2210132C",
        marketing_name="Redmi Note 12 Pro",
        device_name="ruby",
        os_release="13",
        sdk=33,
        build_id="TP1A.220624.014",
        width=1080,
        height=2400,
        cpu_freq_khz=2600000,
        ram_options_gb=(8, 12),
        rom_options_gb=(128, 256),
    ),
    "23113RKC6C": DeviceModelSpec(
        brand="Redmi",
        manufacturer="Xiaomi",
        model="23113RKC6C",
        marketing_name="Redmi K70",
        device_name="vermeer",
        os_release="14",
        sdk=34,
        build_id="UKQ1.230804.001",
        width=1440,
        height=3200,
        cpu_freq_khz=3190000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "2211133C": DeviceModelSpec(
        brand="Xiaomi",
        manufacturer="Xiaomi",
        model="2211133C",
        marketing_name="Xiaomi 13",
        device_name="fuxi",
        os_release="14",
        sdk=34,
        build_id="UKQ1.230804.001",
        width=1080,
        height=2400,
        cpu_freq_khz=3190000,
        ram_options_gb=(8, 12),
        rom_options_gb=(256, 512),
    ),
    "2308CPXD0C": DeviceModelSpec(
        brand="Xiaomi",
        manufacturer="Xiaomi",
        model="2308CPXD0C",
        marketing_name="Xiaomi 14",
        device_name="houji",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1200,
        height=2670,
        cpu_freq_khz=3300000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "24031PN0DC": DeviceModelSpec(
        brand="Xiaomi",
        manufacturer="Xiaomi",
        model="24031PN0DC",
        marketing_name="Xiaomi 14 Ultra",
        device_name="aurora",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1440,
        height=3200,
        cpu_freq_khz=3300000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "V2245A": DeviceModelSpec(
        brand="vivo",
        manufacturer="vivo",
        model="V2245A",
        marketing_name="vivo Y35+",
        device_name="PD2245",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1080,
        height=2408,
        cpu_freq_khz=2200000,
        ram_options_gb=(8,),
        rom_options_gb=(128, 256),
    ),
    "V2219A": DeviceModelSpec(
        brand="vivo",
        manufacturer="vivo",
        model="V2219A",
        marketing_name="vivo X80",
        device_name="PD2183",
        os_release="13",
        sdk=33,
        build_id="TP1A.220624.014",
        width=1080,
        height=2400,
        cpu_freq_khz=3050000,
        ram_options_gb=(8, 12),
        rom_options_gb=(256, 512),
    ),
    "V2309A": DeviceModelSpec(
        brand="vivo",
        manufacturer="vivo",
        model="V2309A",
        marketing_name="iQOO 12",
        device_name="PD2309",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1260,
        height=2800,
        cpu_freq_khz=3300000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "V2354A": DeviceModelSpec(
        brand="vivo",
        manufacturer="vivo",
        model="V2354A",
        marketing_name="vivo X100s",
        device_name="PD2354",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1260,
        height=2800,
        cpu_freq_khz=3400000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "PGBM10": DeviceModelSpec(
        brand="OPPO",
        manufacturer="OPPO",
        model="PGBM10",
        marketing_name="OPPO Reno8 5G",
        device_name="PGBM10",
        os_release="12",
        sdk=31,
        build_id="SP1A.210812.016",
        width=1080,
        height=2400,
        cpu_freq_khz=3000000,
        ram_options_gb=(8, 12),
        rom_options_gb=(128, 256),
    ),
    "PFGM00": DeviceModelSpec(
        brand="OPPO",
        manufacturer="OPPO",
        model="PFGM00",
        marketing_name="OPPO Reno7 Pro",
        device_name="PFGM00",
        os_release="12",
        sdk=31,
        build_id="RKQ1.200903.002",
        width=1080,
        height=2400,
        cpu_freq_khz=2840000,
        ram_options_gb=(8, 12),
        rom_options_gb=(256,),
    ),
    "PHJ110": DeviceModelSpec(
        brand="OPPO",
        manufacturer="OPPO",
        model="PHJ110",
        marketing_name="OPPO Find X7",
        device_name="PHJ110",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1264,
        height=2780,
        cpu_freq_khz=3250000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "2512BPNDAC": DeviceModelSpec(
        brand="OPPO",
        manufacturer="OPPO",
        model="2512BPNDAC",
        marketing_name="OPPO Find X8",
        device_name="2512BPNDAC",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1264,
        height=2780,
        cpu_freq_khz=3620000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "NOH-AN01": DeviceModelSpec(
        brand="HUAWEI",
        manufacturer="HUAWEI",
        model="NOH-AN01",
        marketing_name="HUAWEI Mate 40 Pro",
        device_name="HWNOH",
        os_release="12",
        sdk=31,
        build_id="HUAWEINOH-AN01",
        width=1344,
        height=2772,
        cpu_freq_khz=3130000,
        ram_options_gb=(8,),
        rom_options_gb=(256, 512),
    ),
    "ELS-AN00": DeviceModelSpec(
        brand="HUAWEI",
        manufacturer="HUAWEI",
        model="ELS-AN00",
        marketing_name="HUAWEI P40 Pro",
        device_name="HWELS",
        os_release="12",
        sdk=31,
        build_id="HUAWEIELS-AN00",
        width=1200,
        height=2640,
        cpu_freq_khz=2860000,
        ram_options_gb=(8,),
        rom_options_gb=(128, 256),
    ),
    "ALN-AL00": DeviceModelSpec(
        brand="HUAWEI",
        manufacturer="HUAWEI",
        model="ALN-AL00",
        marketing_name="HUAWEI Mate 60 Pro",
        device_name="HWALN",
        os_release="13",
        sdk=33,
        build_id="HUAWEIALN-AL00",
        width=1224,
        height=2720,
        cpu_freq_khz=2620000,
        ram_options_gb=(12,),
        rom_options_gb=(256, 512),
    ),
    "PGT-AN10": DeviceModelSpec(
        brand="HONOR",
        manufacturer="HONOR",
        model="PGT-AN10",
        marketing_name="HONOR Magic5 Pro",
        device_name="HNPGT",
        os_release="13",
        sdk=33,
        build_id="HONORPGT-AN10",
        width=1312,
        height=2848,
        cpu_freq_khz=3190000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "PHB110": DeviceModelSpec(
        brand="OnePlus",
        manufacturer="OnePlus",
        model="PHB110",
        marketing_name="OnePlus 11",
        device_name="PHB110",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1440,
        height=3216,
        cpu_freq_khz=3190000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "PJD110": DeviceModelSpec(
        brand="OnePlus",
        manufacturer="OnePlus",
        model="PJD110",
        marketing_name="OnePlus 12",
        device_name="PJD110",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1440,
        height=3168,
        cpu_freq_khz=3300000,
        ram_options_gb=(12, 16),
        rom_options_gb=(256, 512),
    ),
    "RMX3560": DeviceModelSpec(
        brand="realme",
        manufacturer="realme",
        model="RMX3560",
        marketing_name="realme GT Neo5 SE",
        device_name="RE58B2L1",
        os_release="13",
        sdk=33,
        build_id="TP1A.220624.014",
        width=1240,
        height=2772,
        cpu_freq_khz=2910000,
        ram_options_gb=(8, 12, 16),
        rom_options_gb=(256, 512),
    ),
    "SM-S9110": DeviceModelSpec(
        brand="samsung",
        manufacturer="samsung",
        model="SM-S9110",
        marketing_name="Samsung Galaxy S23",
        device_name="dm1q",
        os_release="14",
        sdk=34,
        build_id="UP1A.231005.007",
        width=1080,
        height=2340,
        cpu_freq_khz=3360000,
        ram_options_gb=(8,),
        rom_options_gb=(128, 256),
    ),
}

MODEL_KEYS: tuple[str, ...] = tuple(DEVICE_MODELS.keys())


def generate_oaid_for_brand(brand: str) -> str:
    """Generates brand-authentic OAID matching domestic OEM MSA implementations.

    - Xiaomi / Redmi (MIUI / HyperOS): 16-char lowercase hex
    - vivo (OriginOS): 64-char lowercase hex
    - HUAWEI / HONOR / samsung: 36-char UUID v4
    - OPPO / realme / OnePlus (ColorOS): 64-char alphanumeric
    """
    b = brand.strip()
    for _ in range(8):
        if b in ("Xiaomi", "Redmi"):
            candidate = secrets.token_hex(8)
        elif b == "vivo":
            candidate = secrets.token_hex(32)
        elif b in ("HUAWEI", "HONOR", "samsung"):
            candidate = str(uuid.uuid4())
        else:
            candidate = "".join(secrets.choice(_OAID_ALPHABET) for _ in range(64))
        if "000000" not in candidate:
            return candidate
    return str(uuid.uuid4())


def select_model_spec(
    *,
    seed_key: str | int | None = None,
    model: str | None = None,
) -> DeviceModelSpec:
    """Selects a DeviceModelSpec explicitly, deterministically from seed_key, or randomly."""
    if model:
        normalized = model.strip()
        for k, spec in DEVICE_MODELS.items():
            if k.casefold() == normalized.casefold():
                return spec
    if seed_key is not None:
        digest = hashlib.sha256(f"zhihu-device:{seed_key}".encode()).digest()
        idx = int.from_bytes(digest[:8], "big") % len(MODEL_KEYS)
        return DEVICE_MODELS[MODEL_KEYS[idx]]
    return DEVICE_MODELS[secrets.choice(MODEL_KEYS)]


def generate_install_time_ms(now_ms: int | None = None) -> int:
    """Generates a realistic C3 install timestamp 30-209 days ago with sub-day ms jitter."""
    base_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    age_days = secrets.randbelow(180) + 30
    sub_day_ms = secrets.randbelow(86_400_000)
    return base_ms - (age_days * 86_400_000 + sub_day_ms)


def generate_memory_and_storage_mb(spec: DeviceModelSpec) -> tuple[int, int, int, int]:
    """Generates coherent C3 fixed RAM & /data partition storage numbers (in MB) for a model."""
    ram_gb = secrets.choice(spec.ram_options_gb)
    # Kernel-reserved carveout leaves ~94%-97% visible to MemTotal
    total_mem_mb = int(ram_gb * 1024 * (940 + secrets.randbelow(31)) // 1000)
    free_mem_mb = total_mem_mb * (36 + secrets.randbelow(26)) // 100

    rom_gb = secrets.choice(spec.rom_options_gb)
    # /data partition on UFS is ~86%-92% of decimal flash capacity (1 GB = 1000^3 B -> ~953.67 MiB)
    raw_mib = int(rom_gb * 953.67)
    total_storage_mb = raw_mib * (86 + secrets.randbelow(7)) // 100
    free_storage_mb = total_storage_mb * (35 + secrets.randbelow(46)) // 100
    return total_mem_mb, free_mem_mb, total_storage_mb, free_storage_mb
