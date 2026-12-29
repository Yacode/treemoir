# Treemoir 发布说明

## Treemoir 3.0.1（build 2）· 爱情指数按需开启 + 观察周期 8 档 + JSON 健壮性 — 2026-12-29

Treemoir 3.0.1 是 3.0.0（build 1）的修复包，保持产品名、Bundle ID `com.treemoir.app`、数据目录、Keychain 服务与既有隐私边界不变。重点修复人物详情的爱情指数默认暴露问题、补齐观察周期、加固大模型 JSON 解析，并修复 CI 的 Swift 编译超时与 DMG 内 favicon 旧名。

### 新增 / 变更

- **爱情指数默认关闭、手动开启后按需计算**：人物详情默认只显示「友情指数 · 4 个侧面」，不出现爱情指数徽标、3 个爱情侧面、爱情曲线/图例或暧昧推算；人物列表、概览、AI 提示词与默认导出不含爱情内容。详情「友情指数」区块上方新增按人开关「显示爱情指数（手动开启后才会计算）」，偏好仅保存在本机（UserDefaults），换人/重启后未开启者仍隐藏；开启后前端才带 `include_love=1` 调接口，后端只对该人物按需计算 3 个爱情侧面、爱情指数、爱情趋势并缓存；关闭后立即隐藏（不展示缓存）。默认 `/api/people/person`、`/api/people/dimensions`（未传 `include_love=1`）不计算、不返回任何 love 字段；全局统计/预计算不运行 romance 词表与爱情维度。
- **人物「观察周期」8 档**：详情顶部选择器统一为近 1 个月 / 近 3 个月 / 近 6 个月 / 近 12 个月（默认）/ 近 2 年 / 近 3 年 / 近 5 年 / 全部（`1m/3m/6m/12m/2y/3y/5y/all`）；切换时「彼此的温度」、聊天统计（窗口内消息数/首末联系/活跃天或月）、关系趋势粒度与 x 轴一起更新；先显示加载态，不残留上一周期数字；切换人物保持当前周期；切换周期不会重算爱情（缓存命中）。
- **大模型 JSON 健壮性**：新增共享 `engine/src/wca/llm_json.py`，`people_ai._parse_json_text` 与推送卡片 `_parse_json_object` 共用：去 BOM/空白、剥离 think/推理段与 ```json 围栏（含无闭合）、按 `{` 位置用 `JSONDecoder.raw_decode` 提取第一个非空对象（支持嵌套/字符串内花括号/多对象/尾随文本）、修复尾随逗号与常见全角引号/中文冒号/逗号；`normalize_ai_result` 容错缺字段默认、多余字段忽略、数组/字符串/数值类型纠正，空对象/HTML 错误页/无预期字段拒绝。人物印象首次解析失败自动以更强约束 + temperature 0 重试最多 2 次（保留原 prompt），仍失败返回可读错误且不保存半成品；批量生成单个失败不影响其他人物并汇总人话失败原因；解析失败日志仅记录脱敏片段/长度/原因。
- **发布与 CI**：修复 `PushView.swift` 的 `.onAppear` 调试钩子在新 Swift 编译器下 “unable to type-check this expression in reasonable time”（拆为显式类型 helper）；修复 DMG 内 `favicon.svg` 的旧名 title 为 Treemoir；版本全站统一为 **3.0.1（build 2）**（App Info.plist、`wca.__version__`、MCP `SERVER_INFO.version`、`/api/meta`、`/api/bootstrap`、`/api/settings/status`、`/api/welcome`、设置/关于/欢迎、文档）。

### 修复

- 人物详情不再默认展示/计算爱情指数，避免对家人等关系默认产生爱情内容。
- 观察周期由 4 档补齐为 8 档并联动温度/统计/趋势；修复相关窗口展示与切换残留问题。
- LLM 返回带解释、markdown 围栏、尾随逗号、嵌套花括号或全角标点时仍可稳定解析；失败重试可控且不落半成品。
- 更新 DMG 内 favicon title 与版本元数据；DMG 仍固定包含 `LICENSE`、`THIRD_PARTY_NOTICES.md`。

### 已知限制（与 3.0.0 相同）

- 安装包约 408 MB，未达到 ≤300 MB 目标；ad-hoc 本地签名，未做 Developer ID 签名与公证，首次打开需右键 → 打开或系统设置「仍要打开」；没有自动更新。
- 共享语义搜索服务活跃时内存约 1.1 GB（闲置约 10 分钟回落）；新消息同步周期约 30 秒。
- 主密钥需在终端运行随包 `wechat-index-key-import` 手动导入；不自动从旧 Mac 导出钥匙串。
- PDF 正文用 pypdf，复杂排版/扫描版可能不完整；语音暂无转写；语义覆盖取决于已嵌入消息。
- 未验证微信版本会暂停自动同步；推送/人物印象需用户自行配置外部 AI 服务与 Bark，产生费用/网络依赖由用户自行承担。
- 不支持关系网、圈子、散点/聚类图；爱情指数默认关闭，仅供手动开启后作关系观察参考。

### 安装与校验

参见 `USER_GUIDE.md` 第 1 节；先在下载目录执行 `shasum -a 256 -c Treemoir-3.0.1.dmg.sha256`。当前安装包不应覆盖旧版本（旧 `/Applications/Treemoir.app` 如存在请保留备份，按需手动替换）；3.0.1 包尚未自动安装到 `/Applications`。

### 开源

Treemoir 以 **MIT License** 开源；第三方组件与许可见 `THIRD_PARTY_NOTICES.md`。源码与构建说明随公开源码树提供（只读 refresh 助手、无密钥提取代码），公开树不包含真实聊天、真实截图、个人档案种子、构建机路径或密钥。

---

## Treemoir 3.0.0（build 1）· V6 原生 Mac 应用 — 2026-12-29

Treemoir 3.0.0 是首个采用 **SwiftUI + AppKit 原生界面** 的正式版本（原名 WeChatIndex）。它把本机微信聊天整理成一座只属于你的本地记忆库：搜索、附件图库、人物库、消息推送、状态与设置、欢迎向导全部在原生 Mac 应用内完成，**不再提供浏览器/Web 界面，也不含 WKWebView**。

### 新增 / 完成

- **原生 Mac 应用**：主窗口（聊天检索 / 消息推送 / 人物 / 状态与设置）、Dock 与菜单栏年轮图标、`⌘K` 快捷命令面板、`⌘,` 设置窗口、浅色/深色/跟随系统外观与减弱动态效果支持。
- **聊天检索**：首页、智能（原文快找 + 语义重排）/原文模式、会话/时间/类型/发送者/扩展名/大小/附件/群聊筛选、结果高亮与分页去重、上下文面板、附件图库、图片灯箱、原生 Quick Look、Markdown 安全文档预览、复制/下载/新窗口打开。
- **人物库**：搜索、分类、排序、加载更多；详情温度仪表、Swift Charts 关系趋势、7 个侧面维度、聊天统计；AI 人物印象（生成前确认）；编辑档案、标签/别名、关系备注、添加人物与更新统计；「看聊天记录」跳转聊天检索。
- **消息推送**：推送任务列表与更多菜单（预览/编辑/现在推送一次/暂停恢复/复制/删除确认）；3 步向导（会话摘要或关键词发现）逐步校验、仅最后一步保存；AI 模型多线路（主线路 + 备用、沿用主线路、读取可用模型、测试线路）；Bark 手机通知（粘贴链接识别/脱敏卡片/手动编辑/测试/删除确认）；运行记录筛选、摘要展开、复制与再发送确认。
- **状态与设置**：运行状态与健康汇总、重新检查、媒体整理进度、最近错误、复制脱敏诊断、打开日志/数据文件夹、外观、搜索与隐私（最近回看开关/清空）、推送摘要跳转、真实 MCP 配置复制、日志与关于、重新打开欢迎向导。
- **原生欢迎向导**：欢迎 → 检查这台 Mac（微信/权限/主密钥/运行组件/聊天记录）→ 整理（真实进度与阻断态，阻断时不显示后台继续/下一步）→ 完成（有数据/无数据文案区分，完成/跳过写入 `onboarding.json`）。
- **独立运行**：Treemoir.app 可自行启动随包的 headless Python supervisor；若已有健康后台则接管复用，不杀外部进程；退出应用时优雅停止自有进程。默认只走本机 3.0 头鉴权（Bearer / X-WCA-Token），旧版 2.1.1 兼容握手默认关闭。

### 变更

- 产品名统一为 **Treemoir**，Bundle ID `com.treemoir.app`，版本 3.0.0（build 1）；数据目录默认 `~/Library/Application Support/Treemoir/`；Keychain 服务 `com.treemoir.keys` / `com.treemoir.push`。
- 后端版本统一为 3.0.0：`/api/meta`、`/api/bootstrap`、`/api/settings/status`、`/api/welcome` 与 MCP `serverInfo.version` 一致；MCP `serverInfo.name` 为 `treemoir`，工具名保持 `wechat_search` / `wechat_chats` / `wechat_message` / `wechat_attachments` / `wechat_index_status` 兼容。
- 旧 `~/Library/Application Support/WeChatIndex/` 数据目录与旧 Keychain 条目提供只读兼容与运行时回退；不自动搬移、不删除旧数据。
- 安装包为 `Treemoir-3.0.0.dmg`（UDZO，附 `.sha256`），内含 `Treemoir.app`、Applications 链接、`安装与使用说明.txt`、`USER_GUIDE.md`、`RELEASE_NOTES.md`、`CHANGELOG.md`、`LICENSE`、`THIRD_PARTY_NOTICES.md`。

### 移除

- 旧版 2.x Web UI（HTML/CSS/JS/cytoscape 等静态资源）及相关后端静态路由。
- 关系网、圈子/聚类、散点图入口与后端接口/模块（`/api/people/network`、`/api/people/clusters`、`clusters.py`）；V6 只保留人物库与人物详情。
- 打包内真实人物种子（`people_seed.json` 为空）；移除 PyMuPDF 等未使用/许可不合适依赖（PDF 正文使用 pypdf）。

### 修复

- 任务向导时间范围使用后端合法值（`since_last` / `hours` / `days`），修复保存校验不一致。
- LLM/Bark 编辑已有配置时正确回显配置而非误用新建表单。
- 人物「活跃天数」按单聊消息日期重新统计，缺失时显示 `—` 而非误导性的 0。
- 清理构建产物中的本机绝对路径（Python sysconfig、libpython 安装名、移除 runtime 字节码）与旧名文案。
- 减弱动态效果开启时关闭过渡动画与循环脉动（骨架/逐字动画等）。

### 已知限制

- 安装包约 408 MB，未达到 ≤300 MB 目标；ad-hoc 本地签名，未做 Developer ID 签名与公证，首次打开需右键 → 打开或系统设置「仍要打开」；没有自动更新。
- 共享语义搜索服务活跃时内存约 1.1 GB（闲置约 10 分钟回落）；新消息同步周期约 30 秒。
- 主密钥需在终端运行随包 `wechat-index-key-import` 手动导入；不自动从旧 Mac 导出钥匙串。
- PDF 正文用 pypdf，复杂排版/扫描版可能不完整；语音暂无转写；语义覆盖取决于已嵌入消息。
- 未验证微信版本会暂停自动同步；推送/人物印象需用户自行配置外部 AI 服务与 Bark，产生费用/网络依赖由用户自行承担。
- 本版本不支持也不提供关系网、圈子、散点/聚类图。

### 安装与校验

参见 `USER_GUIDE.md` 第 1 节；先在下载目录执行 `shasum -a 256 -c Treemoir-3.0.0.dmg.sha256`。当前安装包不应覆盖旧版本 2.x（旧 `/Applications/Treemoir.app` 如存在请保留备份，按需手动替换）。

### 开源

Treemoir 以 **MIT License** 开源；第三方组件与许可见 `THIRD_PARTY_NOTICES.md`。源码与构建说明随公开源码树提供（只读 refresh 助手、无密钥提取代码），公开树不包含真实聊天、真实截图、个人档案种子、构建机路径或密钥。

---

## 历史版本摘要（旧名 WeChatIndex）

- **2.1.1（build 9）**：移除 Web 关系网/圈子入口，保留人物库；版本 2.1.1。
- **2.1.0（build 8）**：界面与文案打磨、附件文档预览、冷启动优化；仍为 Web UI 过渡版。
- **2.0.0（build 7）**：首次启动向导、DMG 打包与升级备份。
- **1.x**：本地检索/索引/MCP 与共享搜索服务演进（Web 版，已由 Treemoir 3.0.0 原生版取代）。
