# Jev 聊天助手 DeepSeek 版

> Windows 桌面聊天回复助手：基于 [jev-chat-windows](https://github.com/jev-chat/jev-chat-windows) 改造，接入 DeepSeek，内置「狗头军师」与「人情世故」两个 skill，支持微信/QQ 自动识别、按联系人记忆、人物记忆卡、时间戳、表情。**只填入，不自动发送。**

![回复建议](docs/screenshots/home.png)
![设置](docs/screenshots/settings.png)

## 功能

- **微信 / QQ 双平台**：看当前前台窗口属于 `Weixin.exe` 还是 `QQ.exe`，自动跟随；两个聊天软件同时开着也不会认错。
- **两个 skill 按关系路由**：恋人/暧昧/前任/相亲 → 狗头军师；朋友/同事/家人/其他/群聊 → 人情世故。
- **自由文本判读**：意图、对方需要什么、这轮建议、紧张度由 skill 直接总结，不再是从 7 个固定选项里挑。
- **三条候选 + 换一组 + 手动生成**：一次调用同时给出判断和 3 条候选；「换一组」跳过缓存重写；「手动生成」不等对方回复，站在你的角度补上一句或开个新话题。
- **按联系人独立记录**：微信/QQ 上方显示的名字就是 key；新联系人提示「记录 / 忽略」；点记录会自动往上翻抓约 30~40 条历史；改备注后内容重合会自动合并。
- **补录消息**：手机上发过、电脑端没抓到的消息一键补录；翻到连续 3 条已记录内容自动停，去重不重复写。
- **人物记忆卡**：每个确认记录的联系人自动生成 120 字以内的长期记忆（在意什么/雷点/最近约定/说话风格），生成回复时参考；每 30 分钟刷新一次。
- **时间戳**：解析微信/QQ 的时间分隔（`00:10`、`昨天 20:08`、`星期三 15:00`、`2026/08/11 22:59`…），每条消息带年月日时分。
- **表情**：QQ 的 `[捂脸]` 能识别；微信回复只用内置表情白名单（`[旺柴]`、`[吃瓜]`、`[捂脸]` 等，最多 1 个）；QQ 回复用 Unicode emoji。
- **用量统计**：浮窗显示今日调用次数、token 估算与粗估费用。
- **不自动发送**：点「填入」只是把文字粘进输入框，发不发由你按。
- **单实例 / 自动恢复**：重复启动不会再开第二个窗口；聊天窗口暂时没开时每 5 秒自动重试。

## 下载

- 成品（Windows 10/11 64 位）：到 [Releases](https://github.com/zhengzhi123/jev-chat-deepseek/releases) 下载 `Jev-DeepSeek-v*-win.zip`，解压后直接运行。
- 不需要安装 Python。

## 快速开始

1. 解压压缩包。
2. 双击 **`启动 Jev（DeepSeek版）.vbs`**（会先启动本地适配器，再打开浮窗）。如果脚本被拦截，先双击 `adapter.exe`，再双击 `jev-chat-windows.exe`。
3. 点右上角齿轮进设置：
   - 「判断」组填 **DeepSeek API key**（密钥框叫「密钥（判断 / 起草共用）」，填一次两处都用它）；
   - 模型选 `deepseek-chat`，点「获取模型」确认能通；
   - 「你们的关系」选择实际关系（决定用哪个 skill）；
   - 保存。
4. 在微信或 QQ 打开要聊的窗口，保持完整可见（不要最小化）。对方发新消息，浮窗会给建议。

## 使用说明

- **当前会话**：默认「跟随」——微信/QQ 切到哪个聊天就跟到哪个。从下拉框手动选别的会话会变成「浏览中」，只给看不给填，防止填错人。
- **填入**：把候选粘进输入框，不发送。
- **换一组**：同一段对话重新生成 3 条（跳过缓存）。
- **手动生成**：你刚说完一句、对方还没回时，给出你接下来可以发的 3 句——补充上一句或沿着你的话题开个新话题。
- **补录消息**：翻到连续 3 条已记录的消息自动停，期间约 10~30 秒，别动鼠标键盘。
- **记录 / 忽略**：识别到新聊天对象时提示；点「记录」按名字保存并抓最近历史；点 × 只在内存里临时分析。
- **隐私**：截图只在内存中处理，不落盘；聊天记录、记忆卡只存在本机：
  - 记录：`%APPDATA%\jev-chat-windows\records\`
  - 记忆卡：`%APPDATA%\jev-chat-windows\memory\`（可直接编辑或删除）
  - 用量：`%APPDATA%\jev-chat-windows\usage.json`
  - 窗口位置：`%APPDATA%\jev-chat-windows\window.json`
  - `adapter.log` 只在程序目录，只记启动与耗时，不含聊天正文。
  - 只有发给模型的上下文文字会经过 DeepSeek API。

## 两个 skill

| 关系 | skill | 来源 |
| --- | --- | --- |
| 恋人 / 心动 / 暧昧 / 前任 / 相亲 / 自定义含恋爱关键词 | 狗头军师 `skills/romance_*.md` | 改写自 [goutoujunshi](https://github.com/shengjidaguai-china/goutoujunshi)，参考 [qingsheng-skill](https://github.com/tomwong001/qingsheng-skill)（MIT） |
| 朋友 / 同事 / 家人 / 群聊 / 其他 | 人情世故 `skills/general_*.md` | 蒸馏自 [renqing-shigu-skill](https://github.com/IvyYang1999/renqing-shigu-skill)（MIT） |

skill 是纯文本，改完重启适配器即生效。

## 常见问题

- **提示未找到聊天窗口**：先打开微信/QQ 并让聊天窗口完整可见；程序每 5 秒会自动重试，也可以手动开关一下标题栏的采集开关。
- **当前会话名字显示成奇怪符号**：标题被图标挡住或缩放过小时 OCR 可能认错；切一下会话或等标题显示完整。认不出时这一帧不会记录，不会串到上一个人。
- **微信表情包 / 图片消息**：PC 端是图片，读不到文字。
- **时间不完全精确**：微信/QQ 只在间隔较久时才插时间分隔，同一段会话共用一个时间属于正常。
- **杀毒软件提示**：exe 未签名，选择信任即可。
- **填入位置不对**：微信和 QQ 的输入区位置不同，已在两边实测；如果某次仍偏，告诉我输入框位置。
- **生成失败**：DeepSeek 偶发返回非 JSON，会自动重试；仍失败会沿用上一次结果。
- **端口**：适配器固定 `127.0.0.1:8765`，不要改。

## 已知限制

- 仅支持 Windows 10/11 64 位；OCR 目前内置中/英文，韩文/日文走系统 OCR。
- 微信里的自定义表情包无法还原成可发送的表情。
- OCR 偶尔会把相近的字认错。

## 从源码构建

需要 Python **3.11 或 3.12**（rapidocr-onnxruntime 1.4 要求 <3.13）。

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt pyinstaller

# 主程序
pyinstaller --noconfirm --clean jev.spec

# 必须：把 exe 里的 OpenRouter/DeepSeek 地址换成本机适配器（否则会去连外网）
python tools\patch_exe.py dist\jev-chat-windows\jev-chat-windows.exe

# 适配器（skills 打进包里）
pyinstaller --onefile --noconsole --name adapter --add-data "skills;skills" adapter.py
```

## 目录结构

```
app/ core/ main.py jev.spec requirements.txt   # 主程序源码（已含全部改动）
adapter.py                                     # 本地适配器：把 decisions/chat 翻译成 DeepSeek 调用
启动 Jev（DeepSeek版）.vbs                      # 一键启动（先起适配器，再开窗口）
skills/                                        # 两个 skill（4 个 md）
tools/patch_exe.py                             # 给 exe 打本地地址补丁
docs/开发说明.md                                # 相对上游的逐文件改动说明
docs/screenshots/                              # 界面截图
```

## 许可与致谢

- 本项目基于 [jev-chat-windows](https://github.com/jev-chat/jev-chat-windows)（MIT，Copyright rezoch340 and the jev-chat contributors），保留其 LICENSE 与 NOTICE；我们的改动同样以 MIT 发布。
- 第三方组件与许可见 `NOTICE` / `THIRD-PARTY.md`。注意 `PySide6-Fluent-Widgets` 为 GPLv3：非商用可分发，商用需向作者购买授权。
- skill 来源见上文与 `CREDITS.md`。

## 免责声明

AI 生成的回复仅供参考，发送前请自行判断。本项目不会自动发送任何消息，也不收集、不上传你的聊天记录。
