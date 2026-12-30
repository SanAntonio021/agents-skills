# 安装、配置与环境检查

仅在首次安装、换机迁移或依赖报错时读取；日常做汇报无需加载。命令均从实际 `lab-report-slides` 目录用目标 Python（3.10+）执行。

## 1. 默认安装范围

| 技能 | 用途 | 是否默认 |
|---|---|---|
| `lab-report-slides` | 科研内容整理、页面组织与 PPTX 生成 | 是 |
| `pptx` | PPTX 包结构检查、隔离 PowerPoint 原生打开、导出 PNG 及按需原生导出 PDF | 是 |
| `style-vocab` | 个人词表加载与用词检查（词表由用户提供） | 是 |
| `libreoffice-runner` | 仅组会兼容渲染或显式 HTML / 兼容 PDF 导出时需要 | 按需 |

日报默认不依赖 LibreOffice、Poppler 或 `writing-router`。

## 2. Windows 安装步骤

1. **安装技能**：从同一提交的 `SanAntonio021/agents-skills`（`main`）通过受支持技能管理器或 `skill-installer` 安装上述技能目录到启动用户实际主目录（不把整个仓库装成技能，不改远端/WSL 谎称 Windows 已装）。使用 CC Switch 时，添加仓库 `SanAntonio021/agents-skills`、分支 `main`，勾选 `lab-report-slides`、`pptx`、`style-vocab` 三项默认技能并启用对应客户端（组会或显式 PDF/HTML 另选 `libreoffice-runner`）；若管理器只能跟随分支、不能固定提交，安装后须逐项核对实际文件与目标提交一致，不一致不得宣称完成该版本安装。
2. **安装 Python 依赖并自检**：
   ```powershell
   python -m pip install -r requirements.txt
   python -B scripts/check_dependencies.py
   ```
   日报仅需 `python-pptx`、Pillow 和 `tzdata`；仅输入 SVG 时才需 Node.js 与 sharp。
3. **可选 PDF/HTML 兼容渲染依赖**（仅组会或显式 PDF/HTML 需要）：安装 LibreOffice 与 Poppler（`pdftoppm.exe`）并安装 `libreoffice-runner`。无法写入 PATH 时，可在会话设置环境变量或在项目目录保存 `lab-report.local.json`（不提交公开仓库）：
   ```json
   {
     "lo_runner": "<实际技能目录>/libreoffice-runner/scripts/libreoffice_run.py",
     "soffice": "<LibreOffice目录>/program/soffice.com",
     "pdftoppm": "<Poppler目录>/pdftoppm.exe",
     "work_root": "C:/Users/<User>/AppData/Local/Temp/lo-work",
     "diagnostics_root": "C:/Users/<User>/AppData/Local/Temp/lo-diag"
   }
   ```
   优先级为 `LAB_REPORT_*` 环境变量 > `--config` 指定的项目配置 > 自动发现。`work_root` 路径须短于 63 个 UTF-16 单元，避免 LibreOffice 内部缓存超长报错；共享并发锁保留统一位置，不按项目新建。
4. **验收**：运行测试，再用临时合成材料（标明“安装测试，非科研结果”，`allow_text_only=true`）走 `--daily-report` + PowerPoint 原生导出检查一遍。

## 3. 测试命令

```powershell
# 仅测采集逻辑（合成会话，不读个人历史）
python -B -m unittest discover -s tests -p test_collect_sessions.py -v

# 完整单元测试
python -B -m unittest discover -s tests -p "test_*.py" -v
```
