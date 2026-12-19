# 变更记录

## 1.0.0（2026-12-18）

新增 [`merge`](references/contract.md#合并重复父条目)，可在同一资料库中保留指定父条目，补齐集合和标签，并把身份匹配且没有子项的重复父条目移入回收站。支持按原操作编号核对与续做。请求格式沿用 `schema=1`，回执沿用 `executor_version=2`。

直接运行 `scripts/zotero_library.py` 时禁用 Python 字节码缓存，避免在已安装目录中生成额外文件，影响发布核验。
