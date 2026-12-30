# Tongyong-Moren Template Profile

- Public asset: `assets/template/master-default-template.style-profile.json`
- Human-readable report: `references/template/master-default-template-profile.md`
- Builder: `scripts/template/build_master_template.py`

This general-report preset uses the canonical name `tongyong-moren`. It is a recommendation candidate, not permission to start export. Before using it, follow [format explanation and confirmation](../layout-profiles.md#导出前的格式说明与确认); reuse the confirmed settings within the task. Explicit formatting sources take precedence. If you need a concrete `.docx` template locally, under the existing task authorization and proven Office isolation, regenerate it with `python -B scripts/template/build_master_template.py --allow-office-com`. The script refuses to run while `WINWORD.EXE` already exists.

Design sources:

- Cover/title conventions come from the `gongzuo-zongjie` template family.
- Body text, heading hierarchy, captions, appendix, and references come from the `jishu-zongjie` template family.
- Sensitive cover footer text is kept as a neutral placeholder and not copied from the source sample.

Core rules:

- Page setup follows the `jishu-zongjie` margins and first-page layout.
- `Title` is used as the cover/report title style.
- `Heading 1-3` are normalized into the main heading hierarchy.
- `Master Body` is the default body style applied during formatting.
- Custom helper styles are included for cover fields, TOC title, figure/table captions, appendix title, table text, and references.
