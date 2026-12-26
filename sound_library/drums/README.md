# 鼓组音色库

`[drums]` 随项目提供 49 个独立的单击录音。文件名中间的三位数是 MIDI 编号。音色库放在程序同级的 `sound_library/drums` 下。

## 录音来源

以下 43 个鼓件由 [CC0 1.0](CC0.txt) 录音处理而来。链接指向使用的上游版本。

| 鼓件 | 录音库 |
|---|---|
| 28、31、39 | [Versilian Community Sample Library](https://github.com/sgossner/VCSL/tree/7f9e4b50cf48d03092cbcb8091c77bc67cd81409) |
| 52、55 | [Karoryfer Swirly Drums](https://github.com/sfzinstruments/karoryfer.swirly-drums/tree/c40dafe0011cb2e54c0c220ff0fa308a11fc60f5) |
| 35、37、41–48、50、51、54、56、58–81 | [Virtuosity Drums](https://github.com/sfzinstruments/virtuosity_drums/tree/9f04cf9a734527edfbb0a4eee1f674e45bbf71bc) |

36、38、40、49、53、57 保留本项目原有的 WAV 文件。上表和随附的 CC0 声明仅适用于新制作的 43 个文件。

## 重建

在同一目录下放置上述三个仓库，子目录名分别为 `VCSL`、`karoryfer.swirly-drums`、`virtuosity_drums`，保留原目录结构与许可证。在项目根目录运行以下命令，可先输出到独立目录核对。

```sh
python scripts/build_drum_samples.py path/to/sources --output build/drums
```

[脚本](../../scripts/build_drum_samples.py) 列出使用的源文件、截取长度、音高和电平。35 混合了同次底鼓的近讲和顶置话筒，39 错开叠加三次拍手，六个嗵鼓和高低木鱼各自使用独立录音并调整音高。处理时保留开头的瞬态，去除录音前的空白，按最响的 50 毫秒校准并柔化过高的瞬态峰值，最后写为 44.1 kHz、16 位 PCM。脚本不会生成其余六个原有文件。
