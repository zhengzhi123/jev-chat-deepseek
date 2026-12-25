# 第三方组件

| 组件 | 许可证 | 用途 |
| --- | --- | --- |
| PySide6 | LGPL-3.0 | Qt for Python 绑定 |
| PySide6-Fluent-Widgets | GPLv3 | 界面组件（非商用免费；商用需向 https://qfluentwidgets.com/price 购买授权） |
| rapidocr-onnxruntime | Apache-2.0 | 离线中英文 OCR |
| onnxruntime | MIT | 推理运行时 |
| numpy | BSD-3-Clause | 帧处理 |
| opencv-python | Apache-2.0 | 图像处理 |
| windows-capture | MIT | Windows Graphics Capture 绑定 |
| winsdk | MIT | Windows.Media.Ocr 兜底 |
| openai / anthropic / google-genai / typesafe-sdk | Apache-2.0 / MIT | 上游支持的多模型 SDK（本项目默认走 DeepSeek 适配器） |

完整许可文本以各自官方发行包为准；打包 PyInstaller 发布包时这些组件一并分发，其中 PySide6-Fluent-Widgets 的 GPLv3 会约束整个发布包。
