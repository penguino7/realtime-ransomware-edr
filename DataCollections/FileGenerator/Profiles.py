from dataclasses import dataclass
from random import Random

# Thứ tự nhóm dùng chung cho các tỷ lệ phần trăm.
GROUPS = ("text", "office", "pdf", "image", "media", "code", "archive", "database")
CONTENT_PROFILES = {
    "office":    (15, 45, 20, 10,  0,  0,  5,  5),
    "developer": (20,  5,  5,  5,  0, 50,  5, 10),
    "media":     ( 5,  5,  5, 55, 20,  0,  5,  5),
    "general":   (15, 25, 15, 15,  5, 10, 10,  5),
    "archive":   (10, 10, 10, 10,  5,  5, 45,  5),
}
KiB, MiB = 1024, 1024**2
SIZES = ("tiny", "small", "medium", "large", "very_large")
LIMITS = (4 * KiB, 64 * KiB, MiB, 10 * MiB, 50 * MiB + 1)
SIZE_PROFILES = {
    "small":    (40, 40, 15,  5,  0),
    "balanced": (15, 30, 30, 20,  5),
    "large":    ( 5, 10, 35, 35, 15),
}
# Số thư mục con và độ sâu tính từ thư mục gốc.
LAYOUTS = {"flat": (5, 10, 1, 2), "normal": (15, 30, 2, 4), "deep": (30, 60, 3, 5)}

EXTENSIONS = {
    "text": (".txt", ".csv", ".json", ""),
    "office": (".docx", ".xlsx", ".pptx"),
    "pdf": (".pdf",),
    "image": (".jpg", ".png"),
    "media": (".wav", ".mp4"),
    "code": (".py", ".sql", ".cpp", ".html", ".xml"),
    "archive": (".zip",),
    "database": (".ini", ".yaml", ".log", ".db", ".sqlite"),
}


@dataclass(frozen=True)
class FileSpec:
    group: str
    extension: str
    size: str
    target_bytes: int


def bucket(length: int) -> str:
    return next((s for s, limit in zip(SIZES, LIMITS) if length < limit), "oversize")


def quotas(keys, weights, count: int) -> dict[str, int]:
    # Phân bổ phần dư theo tỷ lệ lẻ lớn nhất.
    result = {k: count * w // 100 for k, w in zip(keys, weights)}
    order = sorted(range(len(keys)), key=lambda i: -(count * weights[i] % 100))
    for i in order[:count - sum(result.values())]:
        result[keys[i]] += 1
    return result


def plan(count: int, profile: str, size: str, rng: Random) -> list[FileSpec]:
    if count < 1:
        raise ValueError("Số file phải dương.")
    if profile not in CONTENT_PROFILES or size not in SIZE_PROFILES:
        raise ValueError("Profile nội dung hoặc kích thước không hợp lệ.")
    remaining = quotas(GROUPS, CONTENT_PROFILES[profile], count)
    amounts = quotas(SIZES, SIZE_PROFILES[size], count)
    # Ưu tiên định dạng phù hợp cho hai đầu dải kích thước.
    weights = {
        "tiny":       (8, 0, 2, 1, 0, 8, 1, 6),
        "very_large": (0, 1, 1, 3, 8, 0, 5, 0),
        "large":      (1, 3, 2, 4, 6, 0, 5, 2),
        "medium":     (3, 4, 3, 4, 5, 1, 3, 3),
        "small":      (1, 1, 1, 1, 1, 1, 1, 1),
    }
    # Chừa biên cho chi phí đóng gói và nén.
    ranges = {
        "tiny": (900, 2800), "small": (8*KiB, 48*KiB),
        "medium": (100*KiB, 650*KiB), "large": (1300*KiB, 6*MiB),
        "very_large": (12*MiB, 28*MiB),
    }
    specs = []
    for band, preference in weights.items():
        for _ in range(amounts[band]):
            probs = [remaining[g] * w for g, w in zip(GROUPS, preference)]
            # Với phiên rất nhỏ, ưu tiên loại file và báo sai lệch kích thước thực.
            if not any(probs):
                probs = list(remaining.values())
            group = rng.choices(GROUPS, weights=probs)[0]
            remaining[group] -= 1
            choices = EXTENSIONS[group]
            if group == "database":
                choices = choices[:3] if band == "tiny" else choices[2:]
            if group == "code" and band != "tiny":
                choices = (".html", ".xml", ".sql")
            if group == "media" and band in ("tiny", "small"):
                choices = (".wav",)
            if group == "image" and band == "very_large":
                choices = (".png",)
            specs.append(FileSpec(group, rng.choice(choices), band, rng.randint(*ranges[band])))
    rng.shuffle(specs)
    return specs
