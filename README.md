# InterviewDigest 本地工作台（Windows + OpenCode）

当前正式使用基线：2026-11-25，由用户确认采用。沿用本目录、`start_dashboard.cmd` 启动入口和 `http://127.0.0.1:8876` 地址；目录名称中的 review 为历史命名。版本范围及已知问题见 `FORMAL_VERSION_20261125.txt`。后续修改先备份，再验证。

**定位**：每天采集英文访谈全文并生成选题，在本地网页人工批准后才生成公众号中文深度译介和编辑复核清单。文章需人工审核，**不会自动发布，也不生成英文 X Thread**。

## 0. 系统要求

- Windows 10/11、Warp（PowerShell）、Python 3.10+、已安装并登录 OpenCode。
- Clash Verge HTTP 代理为 `127.0.0.1:7899`，每日任务从 `auto_sources.json` 读取代理配置。
- 当前配置使用 `openai/gpt-6-luna`，复用当前 Windows 用户的 OpenCode 认证；选题和成稿会消耗模型额度。

## 1. 安装与单次试跑

解压到 `C:\InterviewDigest`（路径可改）。在 Warp PowerShell：

```powershell
cd C:\InterviewDigest
py -3 -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
$env:HTTP_PROXY = 'http://127.0.0.1:7899'
$env:HTTPS_PROXY = 'http://127.0.0.1:7899'
$env:NO_PROXY = 'localhost,127.0.0.1,::1'
.\.venv\Scripts\python.exe -X utf8 .\daily_plan.py --dry-run
.\.venv\Scripts\python.exe -X utf8 .\daily_plan.py --collect-only
.\.venv\Scripts\python.exe -X utf8 .\web_dashboard.py
```

如 `py` 不存在但 `python` 有效，用 `python` 替代 `py -3`。

评估版网页地址为 `http://127.0.0.1:8876`，与原版的 8765 端口分开。所有访谈使用统一的标题、状态、内容区和操作区；已成稿的选题默认折叠，预览入口优先展示。「手动更新订阅源」检查所有启用来源，每个来源最多新增 1 篇全文，更新报告但不调用模型，备选来源不采集；任务完成或失败会在页面显示。「采集并生成选题」会采集全文并调用模型准备选题；只有点击「批准选题并生成草稿」才开始成稿。`--dry-run` 只读取本地队列；`--collect-only` 会联网并更新采集报告，但不调用模型。已有网页服务时不要重复启动。

工作台采用订阅阅读器布局：左侧选订阅源，中间按日期排列原始节目标题，右侧查看文章详情。来源、状态、搜索与日期范围可以组合筛选，每页 20 篇；时间统一显示北京时间。手动文章按录入时间排序，旧手动文件可在详情中调整订阅源归类。状态标签可点击：待选题、待确认选题进入选题方向，草稿待审进入全文详情，失败状态联动当前文章日志。空闲时不自动刷新；任务运行时每 15 秒刷新并保留筛选条件。来源诊断折叠在左侧「订阅源检查」。

每篇访谈上方的「生成全文译介」覆盖整场访谈主要内容，非逐字翻译；不需要先生成选题，点击后调用模型，保存到 `output/<日期>/<访谈ID>/full/`，需人工审核。下方选题列表用于另外生成专题文章，全文稿与选题稿分别保存，重复生成已有全文稿不会再次调用模型。当前配置的全文输入上限为 400,000 字符，超限会明确报错，不会截断原文。生成成功只表示草稿已保存，不代表逐章覆盖和事实复核已经通过；复核文件若标有「自动补充待办」，说明模型未返回完整复核清单。

Windows 模型调用优先使用原生 `opencode.exe`，也支持查找 npm 安装的 `@opencode/cli/bin/opencode.exe`。批处理启动器可能将多行提示词截断至第一行，程序对此会明确报错，避免在缺失提示词时生成草稿。

右下角常驻「任务状态与日志」，可切换全部任务或当前文章的最近任务日志，点击「展开完整日志」查看该次任务全文。窄屏自动切为上下布局。文章详情分别保留全文译介、选题批准、各选题稿预览、编辑复核、查看原文和原始链接。

文章行末和详情中均有删除入口。确认后仅在 `dashboard_state.json` 写入回收站标记，不删除原文、选题或草稿文件；自动规划和正常生成入口会跳过该文章，采集缓存也继续保留以避免重复入库。回收站可以恢复文章。任务运行时禁止删除或恢复。此功能没有永久删除操作。

界面样式集中在 `dashboard.css`：白色内容区、浅灰导航栏、暖橙色主操作、绿/黄/红状态标签；使用本机 Segoe UI / Microsoft YaHei 字体，无外部字体或前端依赖。`dashboard_ui.py` 负责三栏布局与筛选，写入操作和本地访问校验仍在 `web_dashboard.py`。

日常启动请在普通 Windows 会话中双击 `start_dashboard.cmd`。启动器只重启占用 8876 端口、完整脚本路径属于本项目且确认空闲的工作台进程，遇到其他程序或运行中任务会停止。请保留启动窗口，关闭时使用 Ctrl+C。若日志显示 OpenCode `PermissionDenied`／`EPERM`，或访问 `.config/opencode` 时出现 `EEXIST`，先检查启动环境；受限工具环境启动的服务可能继承文件系统限制。应从普通 Windows 会话启动，或由助手通过已授权的非沙箱启动命令运行，不要修改凭据或放宽目录权限来绕过。真实模型可用性以实际生成结果为准。

全文稿缺少观点摘录框时，程序可将已有正文中的完整段落排成「观点摘录（编者意译）」，不新增或改写文字，并在编辑复核中记录该调整。调整后仍执行正文长度、章节、来源说明等质量校验；不合格返回稿保留在 `output/_needs_attention/`，不当作成功文章展示。

选题的原文引用校验会合并同一说话人连续字幕中重复的 `Speaker N:` 标签，保留说话人切换边界；原始文字稿不变，引用仍须匹配原文字句。

零模型调用回归测试：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
```

**建议先把一份你有使用权的访谈英文文字稿保存成 `inbox\my_interview.txt`，确认本地流程，再开启 RSS 自动任务。** 可以在文本头部添加 `TITLE:`、`SOURCE_URL:`、`HOST:`、`GUEST:`；避免发布未核实人物或来源。

也可以在工作台点击「手动录入全文」，填写节目标题、原始链接（选填），粘贴完整正文后保存。正文最多 400,000 字符，按原文存入 `inbox/`；相同标题、链接和正文重复提交只保存一份。独立录入页不会自动刷新，校验失败会保留输入内容。保存不调用模型，回到工作台后自行点击「生成选题方案」或「生成全文译介」。保存仅表示用户提供了文字稿，不代表程序已核实全文完整性。也可在对话中提供标题、链接和全文，由助手按相同格式录入。

Guy Raz / How I Built This 仅使用手动录入，自动抓取已停用。在「手动录入全文」的订阅源选项中选择「How I Built This」即可；左侧「手动录入」组明确显示「Guy Raz · 仅手动录入」，已有文章保留。

点击「更新订阅」后进入「本次新入库」分类，展示最近一次完成的更新中成功入库的文章，可继续按来源筛选或点击查看详情。重复、抓取失败和回收站条目不计入；本次无新增时为空。更新进行期间显示上一次已完成的结果和时间，完成后随页面刷新切换到最新批次；来源检查报告保存在 `logs/source_check_*.json`，重启工作台后仍可查看。

## 2. 自定义监测源

当前保留 9 个来源，统一在 `auto_sources.json` 管理，启用状态以该文件为准。Colossus／Invest Like the Best 通过官方 RSS 发现节目，使用 `secrets/colossus_cookies.txt` 中经授权配置的本站点登录 Cookie 获取官网全文。浏览器登录状态不会自动同步；Cookie 过期或被网站撤销后，需要重新授权更新。工作台的「订阅源检查」显示最近检查结果；订阅可用不等于具备公开全文。

| 来源 | 全文获取方式 |
|---|---|
| Tim Ferriss | 官方网页文字稿 |
| Lex Fridman | 官方 RSS 内的全文链接；超出 80,000 字符的稿件保留跳过原因 |
| Alex Kantrowitz／Big Technology Podcast | 官方 RSS；未附公开全文时只报告状态，不把简介入库 |
| Invest Like the Best | 官方 RSS；所查官网全文需登录，不采集预览冒充全文 |
| Masters in Business | 官方 RSS 发布的 SRT 自动字幕 |
| Odd Lots | 官方 RSS 发布的 SRT 自动字幕 |
| The Investor’s Podcast | 官方 RSS；所查官网全文需登录，不采集预览冒充全文 |
| The Meb Faber Show | 官网公开页面中的文字稿地址与完整自动转录 JSON |
| Guy Raz／How I Built This | 官方 RSS；未附公开全文时只报告状态，不下载音频转写 |

所有自动转录仍需人工核查人物姓名、数字和引语。正文沿用完整稿长度限制，不截断超长稿。每日正常采集上限仍为所有来源合计新增 1 篇，选题上限仍为 2 集。

逐源联网验收命令如下，每个来源最多按现有上限新增 1 篇，**不调用模型**，会更新采集队列、报告和日志。它用于逐源验收，不替代每日入口。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B verify_sources.py
```

验收结果保存在 `collection_report.json` 和 `logs/source_check_*.json`；模拟模型、网络失败、字幕解析、缺少全文及审批边界由现有单元测试覆盖。

自动采集来源在 `auto_sources.json` 管理。以下 `config.json` 示例仅适用于旧的直接 RSS 入口，不用于当前每日采集流程：

```json
{
  "sources": [
    {
      "name": "My Show",
      "feed_url": "https://example.com/feed.xml",
      "enabled": true,
      "title_any": ["transcript", "interview"]
    }
  ]
}
```

**注意**：这只是来源配置片段，不能替代整个 `config.json`。RSS 条目如果指向的是音频或 YouTube 视频而没有可阅读的文字稿，就会跳过，不会声称“已经转录”。

RSS 采集顺序：优先读取 Podcasting 2.0 `podcast:transcript`（支持 VTT、TXT）、然后 RSS `content:encoded`，最后尝试抓取公开网页文章。付费墙、反爬保护或授权受限的来源不会绕过；请手动向 `inbox/` 提供已获授权的文字稿。

默认示范来源 `https://tim.blog/feed/` 是 Tim Ferriss 的官方博客 RSS。**这是发现访谈的示例，不代表已获转载、逐字翻译或商业使用许可。**

## 2.1 中文公众号文章排版风格（基于用户截图）

编辑 `wechat_style_guide.md` 即可调整公众号中文版的结构、段落节奏、标题和栏目要求；每次运行时会自动加载。**该文件控制唯一的公众号中文稿的风格，不是事实来源，不能拿例文当作目标访谈的原始材料。**

如你提供了公众号参考样稿的截图或正文，可将其**结构观察**（例如标题形式、开篇导读、分节数、段落长短、信息盒、结尾等）填入文件。不需要修改 `pipeline.py`。已经根据用户补充的三张截图归纳出红色竖线章节标题、米灰底编者按和摘录框、人物主图占位规则、长段落论述等特征。只参考视觉结构与写法，不复制截图中的商标、封面或正文。

## 2.2 特别说明：参考截图的内容类型与版权

用户截图来自一篇独立的财经投资类长文，出现的是「编者按 + 主题分节 + 问题标题 + 重点摘录」形式，并不一定是标准的记者问答。自动生成时会把来自英文访谈/论文/备忘录的内容改写为**有论证层次的编译文章**，而不是逐句复制问答。

原文人物配图、机构 Logo、公众号品牌横幅均需授权或自行设计后由编辑手动插入；程序不抓取参考截图里的照片。摘录框标注为「观点摘录（编者意译）」，避免假装逐字引述。`wechat.html` 是本地排版预览，不是自动发布接口，也不是微信公众号小程序。

可以先用浏览器打开项目根目录下的 `sample_wechat_preview.html`，观察版式。**示例文字是虚构的排版样稿，不可当作真实访谈发布。**

## 3. 输出目录与运行机制

- `inbox/`：手动加入的文字稿
- `output/YYYY-MM-DD/<id>/wechat.md`：微信公众号稿（中文原创摘要/译介）
- `output/YYYY-MM-DD/<id>/wechat.html`：依据截图样式生成的**本地 HTML 排版预览**（标题、红色竖线、米灰引用框、宽松段落）；可在浏览器打开，复制排版后的文章到公众号编辑器进一步调整，实际粘贴保留效果取决于编辑器
- `output/YYYY-MM-DD/<id>/editor_check.md`：需要核查的事实与许可事项
- `output/YYYY-MM-DD/<id>/source.json`：文章原始来源元数据
- `processed.json`：去重记录（仅在中文稿、HTML 预览、复核清单和元数据生成成功后写入）
- `logs/`：每天运行日志

默认每次最多处理 `2` 篇新访谈。超长稿件会自动分段归纳；如果超过 `max_chunks`，会报错并跳过，而不是默默漏掉后半部分。

## 4. 定时任务（试运行确认后再启用）

在 Warp PowerShell 中：

```powershell
cd C:\InterviewDigest
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install_task.ps1 -At 10:00
```

任务名：`InterviewDigest_OpenCode`。安装脚本注册每天本地时间 10:00 的 `.venv\Scripts\python.exe -X utf8 daily_plan.py --max-plans 2`，只采集和选题，失败返回非零退出码。旧 `run_daily.ps1` 也只执行采集和选题。仅修改脚本不会自动更新已经注册的任务，必须核对实际任务动作。

默认在**当前用户登录状态下**运行，需要电脑开机、有网络、Clash Verge 已启动。不要以 SYSTEM 账号运行，否则 OpenCode 认证信息可能不可用。可在 Windows“任务计划程序”里检查历史结果、调整触发时间。没有保持登录时不保证定时触发。网页登录任务可使用 `install_web_dashboard.ps1` 注册，该脚本不修改每日任务。

撤销任务：

```powershell
Unregister-ScheduledTask -TaskName InterviewDigest_OpenCode -Confirm:$false
```

## 5. 注意事项

1. **模型与费用**：使用 `config.json` 指定的模型和当前账户额度；不假定免费，遇到失败不会自动切换其他模型。
2. **版权**：访谈录音、原文及字幕可能有版权。默认生成原创内容摘要、译介与个人评论，**不**生成整篇逐字翻译；若想发表完整翻译，请先获取授权，并在必要时调整提示词。
3. **严谨性**：不能把“文字稿有内容”误当成“核实正确”。对人物、职位、统计数字、投资观点，应在发布前回看原文。
4. **平台发布**：MVP 不请求公众号 API 凭证、不存储登录口令，也不尝试自动点击网页发布。公众号草稿 API 和发布 API 权限随账号类型而异；优先人工审核和手动发布。
5. **隐私**：不要将未公开客户文件和商业秘密交给免费第三方模型。
6. **合规**：不爬取需绕过登录、验证码、付费墙或版权保护的内容，不运行未经同意的账号自动化。

## 6. 诊断

- 模型不可用：核对 `config.json` 的模型与当前 OpenCode 账户，不要自动切换模型或覆盖认证。
- `ECONNRESET`：确认 Clash Verge HTTP 7899、代理规则、网络是否可用；定时任务可能在 Clash 未启动时运行。
- RSS 有新节目却不出稿：若不是完整可读取的文字稿，程序会安全跳过；先将已获授权的文字稿保存到 `inbox/`。
- `No text events` 或 `Missing output section`：检查 `output/_needs_attention/` 和日志，可能是模型未按固定分隔符生成结构化内容。
- 模型超时、请求额度不足：当次任务不会保存到去重记录，下一次会再次尝试。
- 访问外文 RSS 的 TLS 报错：优先修复 Windows 代理，而不是关闭证书验证。

## 7. 可扩展阶段

- YouTube 视频字幕：仅在视频发布者允许且可合法获得文字稿的场景实现；当前并不自动下载/转录 YouTube 视频。
- 编辑审批看板：给 `editor_check.md` 加审核状态、反复修改、定时排期。
- 微信公众号：保留本地 HTML 预览、人工审稿和手动发布，不接入自动发布。

## 8. V4 更新：仅公众号 + 成本比较

- 已**移除**英文 X Thread 的生成指令、解析标记和输出文件；不再消耗模型 Token 生成英文 Thread。
- 不会主动删除旧版本已经生成的 `x_thread.md`，如需清理可自行在旧 `output/` 目录手动删除。
- 在 `config.json` 中更换 `model` 才会切换模型；脚本**没有**免费额度耗尽时自动转付费模型的回退逻辑。
- 使用 `py -3 cost_compare.py --input 30000 --output 6000` 比较预计 Token 费用。相关价格为 **2026-11-12 的 OpenCode Console 公示值**，非实时账单。
- 详细定价和测算限制见 `MODEL_COSTS.md`，可用 `opencode models` 检查可用模型。
## 9. V5.5 优化更新（工程加固与全源双通道采集）

- **OpenCode 运行目录隔离**：`pipeline.py` 通过 `prepare_opencode_cwd()` 在系统临时目录中运行 `opencode`（仅同步 `opencode.json` 权限限制），彻底阻断项目根目录 `AGENTS.md` 污染选题 JSON 输出。
- **跨进程状态原子锁**：新增 `storage.py`，对 `processed.json`、`dashboard_state.json`、`collection_state.json` 统一采用随机临时文件 + `fsync` + `os.replace` 原子写入与跨进程文件锁（Windows `msvcrt` / POSIX `fcntl`）。
- **长访谈直读上限提升至 400,000 字符**：`config.json` 与 `auto_sources.json` 上限由 80,000 提升至 400,000 字符，重新启用 Lex Fridman、Odd Lots、Masters in Business 长访谈，同时收紧 `guard_article()` 对 `## 编者按` 长度/段数的校验并优化 `normalize_full_takeaway()` 选段逻辑。
- **全 9 源双通道采集与自动回退**：
  - *Invest Like the Best* 与 *The Investor's Podcast* 支持在 `secrets/colossus_cookies.txt`、`secrets/tip_cookies.txt` 中放入导出的 Netscape 格式浏览器 Cookie 抓取官网官方全文；未配置或登录过期时自动回退至官方 YouTube 频道拉取公开英文字幕。Colossus 的 `Access the full transcript` 内容门槛通过 `.content-gate__notice` 识别；公开预览会明确报登录限制，不作为全文入库。浏览器已登录不代表采集器自动拥有登录状态，需在获得授权后单独配置该站点凭据。YouTube 备选也可能限流，不能保证补齐全文。
  - *Big Technology Podcast* 与 *How I Built This* 通过官方 YouTube 播放列表/频道 Atom RSS 拉取公开英文字幕（优先 `youtube-transcript-api`，失败时自动降级调用本机 `yt-dlp`，不下载音视频）。
  - 网络层升级为 3 次指数退避重试，重试时强制 `Connection: close` 缓解代理 `SSLEOFError`。
- **工作台体验与成本可观测**：新增 `/check/<id>/<tid>` 在网页直接查看 `editor_check.md`；卡片完整列出同集全部选题预览与 `auto_failures_held` 一键解锁；打通手动 `inbox/` 队列；修复 `/approve` 与 `/retryplan` 并发忙碌返回 `409`；`source.json` 自动记录 OpenCode 返回的 `llm_usage` Token 与费用。
- **升级后首次运行**：请执行 `.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt` 补装 `youtube-transcript-api` 与 `google-genai`。

## 10. 微信公众号配图生成（Gemini 生图 API）

- **定位与时机**：成稿后在「审稿与复制预览」页面按需触发，不与写稿绑定自动扣费。
- **API 密钥配置**（任选一种，均不入库、不进日志）：
  1. 推荐：将 Google AI Studio / Gemini API Key 单行纯文本保存至 `secrets/gemini_api_key.txt`。
  2. 或在当前会话设置环境变量 `GEMINI_API_KEY`（或 `GOOGLE_API_KEY`）。
- **模型与默认参数**（在 `config.json` 的 `image_generation` 调整）：
  - 默认模型：`gemini-3.1-flash-image-preview`（分辨率 `1K`）。
  - 组合：1 张 `21:9` 公众号封面图（默认采用 `interview_quote_card` 横版访谈金句卡标准，参考 `style_references/cover_interview_reference.png` 的左文右人暗调棚拍版式并替换为当前文章中文金句与受访者信息，如需更换风格可替换该基准图片或修改 `cover_style_preset`）+ 最多 3 张 `16:9` 文内概念插图（默认嵌入对应小节首段后）。
  - 视觉规范：文内插图沿用 `wechat_style_guide.md` 财经深度译介社论风（米白纸感底色、炭黑线稿、砖红点缀），禁止生成真人肖像与真实公司商标；封面图严禁复制参考图中的原商标或外文水印。
- **工作台使用**：在审稿预览页右侧切换至「公众号配图」标签，可先点击「规划配图方案」（复用当前 OpenCode 文本模型，生成并可人工修改中英文图注、小节位置与提示词），再点击「一键生成全部配图」或单张重绘；支持单张下载、ZIP 打包下载，以及点击「复制公众号富文本」时自动把内嵌图片打包带入剪贴板。
