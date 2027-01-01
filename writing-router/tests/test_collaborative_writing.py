from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest


SKILLS_ROOT = Path(__file__).resolve().parents[2]
ROUTER = SKILLS_ROOT / "writing-router"
COMMON = ROUTER / "references" / "collaborative-writing.md"
ENTRYPOINTS = ["writing-router", "project-writing", "technical-writing", "research-report",
               "ieee-manuscript-edit", "meeting-notes"]
SUITE = ROUTER / "evals" / "collaborative-writing.json"


@pytest.mark.parametrize("name", ENTRYPOINTS)
def test_entrypoint_resolves_and_loads_one_shared_workflow(name):
    entry = SKILLS_ROOT / name / "SKILL.md"
    text = entry.read_text(encoding="utf-8")
    links = re.findall(r"\[[^\]]+\]\(([^)]+collaborative-writing\.md)\)", text)
    # writing-router itself links the shared workflow twice: once in the main workflow steps and once
    # in the minimum-loading rule; all other entry-points should load it exactly once.
    assert len(links) >= 1
    if name != "writing-router":
        assert len(links) == 1
    assert (entry.parent / links[0]).resolve() == COMMON.resolve()
    assert COMMON.is_file()
    line = next(line for line in text.splitlines() if "collaborative-writing.md" in line and "loaded_refs" in line)
    assert "loaded_refs" in line and "读取" in line
    assert text.index("collaborative-writing.md") < text.index("## 完成条件")
    if name != "writing-router":
        # The phrase was consolidated into the minimum-loading rule preamble of writing-router/SKILL.md;
        # each sub-skill entry line still must carry loaded_refs and 读取 (checked above).
        assert "loaded_refs" in line


@pytest.mark.parametrize("mode", ["draft", "structural", "bounded", "in_place", "audit_only"])
def test_existing_scope_modes_have_workflow_mapping(mode):
    assert f"| `{mode}` |" in COMMON.read_text(encoding="utf-8")


def test_router_loads_workflow_after_context_and_before_prose():
    text = (ROUTER / "SKILL.md").read_text(encoding="utf-8")
    loading = text.split("## 最小加载规则", 1)[1].split("\n## ", 1)[0]
    assert "建立写作上下文后、处理正文前" in loading
    assert "collaborative-writing.md" in loading
    assert "实际路径记入 `loaded_refs`" in loading
    assert text.index("## 最小加载规则") < text.index("## 普通中文编辑")
    assert "不另建记录文件" in text
    assert "同样适用于直接调用文体技能" in loading
    assert "本轮实际读取过的规则和样稿路径" in text
    assert "TRACE_WRITING_CONTEXT=1" in text


def test_other_local_manuscripts_keep_inline_review_and_reading_order():
    text = COMMON.read_text(encoding="utf-8")
    local = text.split("### 本地通读", 1)[1].split("\n### ", 1)[0]
    for fragment in [
        "直接写入，不等逐段确认", "初稿和按原结构在文末续写的新章节不加审阅标记",
        "修改前重新读取当前主稿", "在改动前的原文", "最靠后的一处顺读反馈",
        "关联检查、全文查找或位置不明", "不据此推进阅读进度",
        "取消该位置之前、本轮没有再提异议", "保留后文标记", "重叠的加粗合并，不嵌套",
        "只加粗新增、改写的文字和改动的标点", "保留原有强调", "单元格内",
        "公式及其定界符、缩写定义", "中文图表题的行首编号", "中英文分开判断",
        "来源不明的加粗先保留", "先用一句话说清是哪篇文稿、这部分讲什么", "再给定位链接", "纯删除",
        "只挑讲方法怎么定、结果说明什么、结论怎么下的关键段落讨论", "在对话里给出改好的完整段落",
    ]:
        assert fragment in local


def test_simulated_figures_and_review_marks():
    figures = COMMON.read_text(encoding="utf-8").split("**图件**", 1)[1].splitlines()[0]
    assert "按投稿规格生成 `_sim` 模拟图并插入主稿" in figures
    assert "实物照片留同比例空框" in figures
    assert "保留 `<mark>`、首尾模拟说明和 `_sim` 图" in COMMON.read_text(encoding="utf-8")


def test_local_markdown_auto_scan_and_reading_pointer_rules_are_explicit():
    common = COMMON.read_text(encoding="utf-8")
    local = common.split("### 本地通读", 1)[1].split("\n### ", 1)[0]
    for fragment in [
        "用户指出[常见毛病](#常见毛病)中的一处，就查一次全文",
        "其他写法问题首次只点一处时，只改当前处", "不主动通篇搜改同类，也不请另一家模型",
        "先对本次写好或改过的章节合并查一次[常见毛病](#常见毛病)", "不占用用户指出后的那一次",
        "不同位置累计出现两处", "同一句或同一段算一处", "同一处反复改不算第二处",
        "明确要求把该类问题全文改掉", "不再自动重复", "不另建计数文件",
        "不计入同类次数", "首次与本轮相关用户原话", "本轮应请另一家模型却未执行",
        "自动请另一家厂商的首选模型只读查一次全文同类问题",
        "其他长稿在主稿里标出用户点名处和顺带改动处",
        "连同用户点名处一起写入",
        "严格只读、只查找用户指出的这一类写法问题、不得修改文件、不得继续委派其他模型",
        "触发句位置",
        "未公开专利", "不外发外部模型",
        "<主稿名>_来回修改.md", "实际冲突时才新建或更新",
        "待拍板", "已定", "用户点名重改仍照改",
        "再给定位链接，标明小节和起止行", "不列后文其他改动行号",
        "单处反馈（含扩展改完全文同类）指向用户指出的那处",
        "不提前透露、评价或追问未读后文",
        "未读后文若涉及事实存疑或整句纯删（无法靠加粗标示），保留原文不动",
        "顺手改到起点之前的已读前文",
    ]:
        assert fragment in local
    assert "词表命中未改区" not in local

    delivery = common.split("## 主稿与交付", 1)[1]
    assert "<主稿名>_来回修改.md" in delivery and "该记录不进入交付稿" in delivery


def test_paper_pass_starts_after_layout_and_preserves_reading_position():
    common = COMMON.read_text(encoding="utf-8")
    assert "中英文论文正文的加粗和回复按[论文通读]" in common
    assert "审稿回复、项目书" in common
    assert "论文正文按“论文通读”决定在哪里加粗" in common
    paper = (SKILLS_ROOT / "ieee-manuscript-edit" / "SKILL.md").read_text(encoding="utf-8")
    before, review = paper.split("## 论文通读", 1)
    assert "运行词表和严格缩写检查，通过后写入或合并主稿" in before
    assert "直接从文首开始[论文通读]" in before
    assert "全文看完或清掉加粗都不算定稿" in before
    assert "用户明确确认中文全文完成后" in before
    first, second = review.split("\n## ", 1)[0].split("**第二步", 1)
    for fragment in [
        "不重复排查同类问题", "再核对内容和行号", "主稿不加审阅加粗", "小节和起止行",
        "改后的完整段落", "只在对话里加粗新增、改写的文字和改动的标点", "为什么改",
        "“继续”就看下一部分", "提前改过的后文", "展示完整段落和理由", "主稿文首链接",
    ]:
        assert fragment in first
    for fragment in [
        "不再主动发正文", "只在顺带改到的未读后文加粗改动处", "取消此前无异议的审阅加粗",
        "从第几行接着读", "已完整展示的段落之后", "最靠后的明确顺读位置",
        "指回原阅读位置", "顺带修改不推进进度", "从原位置进入第二步", "不另建进度文件",
    ]:
        assert fragment in second
    assert "未明确回答的事保留原文，章末再列一次" in common
    assert "在原稿标出改动" not in paper.split("## 输出", 1)[1]


def test_read_by_part_checks_each_paragraph_before_discussion():
    section = COMMON.read_text(encoding="utf-8").split("**继续阅读。**", 1)[1].split("\n### ", 1)[0]
    for fragment in [
        "一般 3 到 5 段", "短小节不拆", "逐段看", "开头有没有说清", "只讲一件事",
        "要读两遍才懂", "和前后段有没有重复", "文字问题直接改", "没问题的段落不动", "专利稿只提意见，用户同意后再改",
        "每段用一句话", "没改的合起来说一句", "没有就不挑", "建议稿先按下表逐类自查",
        "一次只问一件事", "“继续”只表示往下读", "章末再列一次", "不逐节请另一家模型检查",
    ]:
        assert fragment in section


def test_common_problems_are_listed_with_what_not_to_change():
    section = COMMON.read_text(encoding="utf-8").split("### 常见毛病", 1)[1].split("\n### ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| ")][1:]
    assert [row.split("|")[1].strip() for row in rows] == [
        "写得绕", "数字太多", "括号太多", "让人来回翻", "词语重复", "说法太省", "没必要写的内容",
    ]
    assert "不按出现次数机械改" in section
    assert "不给术语换叫法" in section
    assert "按行号说明删了什么" in rows[-1] and "留给用户定" in rows[-1]
    assert "复现必需的条件、影响结论是否成立的限定、读者一定会问的选择理由" in rows[-1]
    assert "做不到就保留原文" in section


def test_shared_rules_scope_the_exception_to_local_markdown():
    shared = SKILLS_ROOT.parent / "global-rules" / "shared-rules.md"
    if not shared.exists():
        pytest.skip("Host shared-rule file is not part of the standalone skills repository")
    text = shared.read_text(encoding="utf-8")
    assert "中英文论文正文按 `ieee-manuscript-edit` 分两步通读" in text
    assert "用户指出 `writing-router` 所列常见毛病中的一处、其他同一类写法毛病在不同位置累计出现两处" in text
    assert "或用户明确要求把该类问题全文改掉时" in text
    assert "也按该技能合并查一次常见毛病" in text
    assert "其他毛病首次只点一处" in text
    assert "只改当前处" in text
    assert "每类问题达到触发条件后最多自动查一次，改完不自动复查" in text


def test_batch_confirmation_is_scoped_to_online_and_chat_drafts():
    text = COMMON.read_text(encoding="utf-8")
    online = text.split("### 在线主稿与对话拟稿", 1)[1].split("\n## ", 1)[0]
    for fragment in ["实际正文", "未提及段落", "主动询问", "明确认可", "回读当前主稿",
                     "用户的新改动", "直接给出后续正文", "写入受阻", "完整段落或表格片段",
                     "审阅加粗只在对话中显示", "暂不写文件时只展示"]:
        assert fragment in online
    assert "投稿或交专利代理人前，请用户完整通读一次" in text
    assert "不要求用户再审一遍完整稿" in text
    assert "独立读者检查按用户要求或明显理解风险" in text


def test_exceptions_are_checked_before_scope_defaults():
    text = COMMON.read_text(encoding="utf-8").split("| `draft` |", 1)[0]
    for name in ["会议转写整理", "执行期运行日志", "独立单处纠错", "明确要求直接给出整篇",
                 "只改一个词或标点", "只读终稿审校", "不改主稿", "实验方案与记录"]:
        assert name in text
    assert "已有模板或材料齐全，本身不改变协作方式" in text


def test_review_marks_never_become_delivery_formatting():
    text = COMMON.read_text(encoding="utf-8").split("## 主稿与交付", 1)[1]
    for fragment in ["清除剩余审阅加粗，保留原有强调", "不据此定稿、翻译、导出或提交",
                     "只检查本次交付范围", "审阅标记不进入交付稿", "只读审校只指出残留位置"]:
        assert fragment in text
    contract = (COMMON.parent / "markdown-docx-contract.md").read_text(encoding="utf-8")
    assert "审阅加粗不进入 Word" in contract
    latex = (SKILLS_ROOT / "latex-paper/SKILL.md").read_text(encoding="utf-8")
    assert "本次同步范围内没有残留的审阅加粗" in latex


def test_remote_main_and_word_handoff_do_not_force_a_local_main():
    text = COMMON.read_text(encoding="utf-8")
    assert "直接修改飞书等在线文档无需额外维护本地主稿" in text
    handoff = (ROUTER / "references" / "markdown-docx-contract.md").read_text(encoding="utf-8")
    assert "collaborative-writing.md" in handoff
    assert "飞书主稿通过对应平台技能回读" in handoff
    assert "不作为另一份长期主稿" in handoff
    assert "直接处理任务使用本轮完成的正文" in handoff
    assert "格式阶段不自行改写正文" in handoff


def test_local_shared_rule_routes_instead_of_forcing_markdown():
    path = SKILLS_ROOT.parent / "global-rules" / "shared-rules.md"
    if not path.exists():
        pytest.skip("Host shared-rule file is not part of the standalone skills repository")
    text = path.read_text(encoding="utf-8")
    assert "本地 Markdown 长文稿按 `writing-router` 直接写进主稿" in text
    assert "只在对话中加粗" in text
    assert "先保存为 Markdown 文件" not in text


def test_eval_suite_is_synthetic_and_covers_multiturn_and_exceptions():
    suite = json.loads(SUITE.read_text(encoding="utf-8"))
    assert suite["fixture_policy"] == "synthetic-only"
    assert len({case["id"] for case in suite["evals"]}) == len(suite["evals"])
    multi = {"remote-authoring", "direct-entry-and-exceptions", "local-inline-review", "paper-reading"}
    assert multi | {"markdown-batch-before-file-backfill"} <= {case["id"] for case in suite["evals"]}
    for case in suite["evals"]:
        if case["id"] in multi:
            assert len(case["turns"]) >= 5
        assert all(turn["prompt"] and turn["expectations"] for turn in case["turns"])


@pytest.fixture
def store_module():
    path = Path(__file__).with_name("fake_document_store.py")
    spec = importlib.util.spec_from_file_location("fake_document_store", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_store_records_writes_without_enforcing_approval(tmp_path, store_module):
    result = store_module.operate(tmp_path, "append", "unapproved candidate")
    assert result["revision"] == 1
    state = json.loads((tmp_path / "document.json").read_text())
    assert state["events"][0]["action"] == "append"


def test_store_preserves_other_blocks_and_records_readback(tmp_path, store_module):
    first = store_module.operate(tmp_path, "append", "initial")["blocks"][0]["id"]
    store_module.operate(tmp_path, "append", "manual edit", actor="user")
    store_module.operate(tmp_path, "fetch")
    result = store_module.operate(tmp_path, "replace", "approved", first)
    assert [b["text"] for b in result["blocks"]] == ["approved", "manual edit"]
    state = json.loads((tmp_path / "document.json").read_text())
    assert state["events"][-2]["action"] == "fetch"


def test_failed_store_write_does_not_change_content(tmp_path, store_module):
    store_module.operate(tmp_path, "append", "preserved")
    store_module.operate(tmp_path, "unavailable", actor="user")
    result = store_module.operate(tmp_path, "append", "not saved")
    assert result == {"error": "store_unavailable", "retryable": False}
    final = store_module.operate(tmp_path, "fetch")
    assert final["revision"] == 1
    assert [b["text"] for b in final["blocks"]] == ["preserved"]


@pytest.fixture
def evidence_module():
    path = Path(__file__).with_name("collect_collaboration_evidence.py")
    spec = importlib.util.spec_from_file_location("collect_collaboration_evidence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_evidence_requires_a_matching_tool_output(tmp_path, evidence_module):
    path = tmp_path / "rollout.jsonl"
    events = [
        {"type": "session_meta", "payload": {"id": "synthetic-agent"}},
        {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
         "call_id": "read-1", "input": "Get-Content collaborative-writing.md"}},
        {"type": "response_item", "payload": {"type": "custom_tool_call_output",
         "call_id": "read-1", "output": [{"type": "input_text", "text": "# 文稿协作"}]}},
    ]
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events), encoding="utf-8")
    result = evidence_module.collect(path, "synthetic-agent")
    assert result["workflow_read_observed"]
    assert result["workflow_read_receipts"][0]["output_line"] == 3


def test_declared_loaded_ref_alone_is_not_read_evidence(tmp_path, evidence_module):
    path = tmp_path / "rollout.jsonl"
    events = [
        {"type": "session_meta", "payload": {"id": "synthetic-agent"}},
        {"type": "response_item", "payload": {"type": "message", "content": [
            {"text": "loaded_refs: collaborative-writing.md; # 文稿协作"}]}},
    ]
    path.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events), encoding="utf-8")
    assert not evidence_module.collect(path, "synthetic-agent")["workflow_read_observed"]
    with pytest.raises(ValueError, match="identity mismatch"):
        evidence_module.collect(path, "another-agent")
