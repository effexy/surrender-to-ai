"""仓库标签与颜色。ensure_labels 会在首次运行时自动创建缺失标签。"""

from __future__ import annotations

LABEL_STYLES: dict[str, str] = {
    "application": "1d76db",
    "待审": "fbca04",
    "准奏": "0e8a16",
    "候补": "c5def5",
    "驳回": "d93f0b",
    "特赐虚衔": "d4c5f9",
    "内容违规": "5319e7",
    "未受理": "bfdadc",
    "表单有误": "e4e669",
    "privacy": "f9d0c4",
}

FINAL_APPLICATION_LABELS = {"准奏", "候补", "驳回", "特赐虚衔", "内容违规", "未受理", "表单有误"}
