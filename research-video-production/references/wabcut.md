# Wabcut 0.7 字幕和导出

## 读取工程字幕

用 `wabcut-cli cmd <工程.wabcut> --json <请求>` 将整个请求作为一个参数传入。Windows PowerShell 5.1 调用原生程序时可能丢失 JSON 内的双引号，可用 Python 参数列表，或把同一请求写入临时 UTF-8 文件，改用 `wabcut-cli cmd <工程.wabcut> --json-file <请求.json>`。

先发 `{"command":"sequence.summary","params":{}}`，核对返回的 `data.sequence.id` 和 `data.captionTracks` 中启用的轨道。多序列工程在 `params` 中指定目标 `sequence`。下例的编号要换成查到的实际标识，不能用列表顺序代替。

```python
import json
import subprocess

request = {"command": "captions.get", "params": {"sequence": 1, "captionTrack": 2}}
subprocess.run(["wabcut-cli", "cmd", "example.wabcut", "--json", json.dumps(request)], check=True)
```

示例中的程序路径和工程名换成实际值。要导出临时 SRT，把命令换成 `captions.export` 并在 `params` 中增加 `path`。检查已有轨道无需重新转写或保存工程。按项目帧率比较文字和起止帧，区分毫秒取整与实际错帧。

## 字幕高度与试导

底部居中（`"placement":"bottom"`）时，实测单改 `positionY` 不移动字幕。调整 `safeArea`，增大底部留白可上移字幕，以实际烧录位置为准。现场试投按[输出与审片](../SKILL.md#输出与审片)检查。

工程中有字幕仍可能默认不导出。在临时工程副本上设入点和出点，用 `wabcut-cli render <工程.wabcut> <输出.mp4>` 加 `--range in-out` 试导。给 `--set` 传单个 JSON 参数 `{"captions":"burnIn"}`，用上面的参数列表写法保留引号。仅将 `captions` 改为 `none` 再导一份到另一文件。按同一帧对照有字和无字画面，检查浅底、最长行和重要标注附近的字形、描边、阴影与遮挡。

## 批量导出与流检查

并行或分批导出时，逐版指定 `--sequence`、`--preset`、`--encoder` 和 `--output-space`，按目标画幅和交付规格填值。每版使用独立的工程和输出路径。

默认导出的 MP4 可能附带一个只有一包的时间码数据流（`TimeCodeHandler`，`tmcd`）和同名的 `.provenance.json` 说明文件，两者都是正常产物。检查音视频时先按流类型选取 `video` 和 `audio`，跳过没有 `codec_context` 的数据流。重封装按类型映射所需轨道，不能按流序号猜音轨或把 `tmcd` 当成音频。
