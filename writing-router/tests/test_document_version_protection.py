from __future__ import annotations

import json
from pathlib import Path


SKILLS_ROOT = Path(__file__).resolve().parents[2]
REFERENCE = SKILLS_ROOT / "writing-router" / "references" / "document-version-protection.md"
SKILLS = ["writing-router", "project-writing", "ieee-manuscript-edit", "latex-paper"]


def test_reference_protects_user_edits_without_forcing_git():
    text = REFERENCE.read_text(encoding="utf-8")
    for fragment in [
        "保护用户手工修改", "保持原路径并原位更新", "再次核对文件哈希与本轮读取时一致",
        "保留无关暂存、未提交和未跟踪内容", "只停止该 Git 操作",
        "不为普通文稿默认初始化仓库", "只有当前请求或项目约定要求版本记录时才提交",
        "先确定目标版本和文件", "不强制改写历史",
    ]:
        assert fragment in text


def test_writing_skills_use_the_reference_and_evals_match_it():
    for name in SKILLS:
        root = SKILLS_ROOT / name
        assert "document-version-protection.md" in (root / "SKILL.md").read_text(encoding="utf-8")
        payload = json.loads((root / "evals" / "evals.json").read_text(encoding="utf-8"))
        assert payload["skill_name"] == name and payload["evals"]
        text = json.dumps(payload, ensure_ascii=False)
        for outdated in ["git init -b main", "询问是否初始化", "先询问 baseline", "保存目标稿 baseline"]:
            assert outdated not in text
