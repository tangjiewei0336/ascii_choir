# Shinyguitar 实录吉他

## 单音录音

[Karoryfer Samples 的 Shinyguitar](https://github.com/sfzinstruments/karoryfer.shinyguitar/tree/57243cca85277dbcc120ce17c6178032f93c80f3) 由 D. Smolken 演奏和映射，录的是同一把拱面吉他。上游使用 [CC0 1.0](LICENSE.txt)。这里采用录音素材和分层演奏思路，播放引擎由 ASCII Choir 实现，无需安装 SFZ 播放器。

- `acoustic.zip` 以话筒录音为主，`electric.zip` 存拾音器录音。为补足低音弦的基音，木吉他还混入同一次拨弦的拾音器低频。打包时根据起振后的波形对齐极性和相位，保留话筒录下的拨弦时刻。
- 每包包括 17 个原始音高、4 档力度和每档 4 次拨弦，另有 68 个收弦声和 24 个单弦闷音。
- `音高_力度_轮次.flac` 的音高是 MIDI 编号，力度 1–4，0 表示收弦，轮次 0–3。`mute_弦号_轮次.flac` 中弦号从低到高依次为 1–6。
- 从原始 44.1 kHz 单声道录音截取最多 4 秒，保留拨弦瞬态，去除低频杂波，按琴弦起振后的电平校准，末尾淡出。包内为 22.05 kHz、16 位 FLAC。每包都附有上游许可证。

发布包已包含处理后的录音。若要重建，在仓库根目录用项目 Python 环境执行以下命令，输入文件为[固定版本的源码压缩包](https://codeload.github.com/sfzinstruments/karoryfer.shinyguitar/zip/57243cca85277dbcc120ce17c6178032f93c80f3)。脚本会先核对源文件摘要。

```sh
python scripts/build_shinyguitar.py path/to/shinyguitar.zip
```

## 电吉他箱体

`4x12_slant.wav` 来自 [0xFX 所收录的箱体脉冲响应](https://github.com/averagenative/0xFX/blob/5b248779c96dce6e64d0ed29cfa598014dc4d3c4/resources/ir/bundled/README.md)。该项目注明素材来自 zoyd 发布的 [650 Assorted Cabinet Impulses](https://musical-artifacts.com/artifacts/252)，属于公有领域。此处保留[原文件](https://raw.githubusercontent.com/averagenative/0xFX/5b248779c96dce6e64d0ed29cfa598014dc4d3c4/resources/ir/bundled/4x12_slant.wav)，渲染时再合为单声道、匹配采样率并校准增益。

SHA-256 `9c54a6e4d5144e8bdcda1a75875adaff384e2a0d0036724a5d24e746e416db32`
