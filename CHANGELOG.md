# 更新日志

本文件按 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 组织，版本号遵循 SemVer。

每个版本段必须有一行审计结论；结论为「需先修」时不得发布。

## [0.2.1] - 2026-12-21

> 审计：audit-eat-logger · 可发布（三项 logger 改动：src 三个模块只保留 from astrbot.api import logger；AST 扫描 0 命中、2 条变异回退即红、637 用例全绿）

### 修复
- `src/dishbook.py`、`src/gallery.py`、`src/picker.py`：删除 `import logging` 与 `logging.getLogger(...)` 回退分支，日志记录器必须且只能 `from astrbot.api import logger`。
- 删除 `tests/test_dishbook.py` 旧的「无 astrbot 时回落标准库 logger」用例；新增 2 条守卫：AST 扫描 `src/*.py` 与 `main.py` 禁止 `import logging` / `logging.getLogger`（含 `logging.*` 子模块写法）；三个模块的 `logger` 必须就是 `astrbot.api.logger` 本身。
- 文档/docstring 去掉「回落标准库 logger」的表述。

### 测试
- 用例 636 → 637（替换 1 条 + 新增 2 条）。

## [0.2.0] - 2026-12-09

指令支持口语 / 方言 / 多关键词变体；仍是整句匹配，不相关的话照旧不回应。

### 新增
- 变体语法（整句）：可选时段词 + 吃/食/呷/咥/啖/整 + 可选量词(点/点儿/些) + 什么/啥/啥子/乜嘢/咩/么子 + 可选「好」+ 语气词。
  例：`吃啥`、`吃什么`、`吃点啥`、`吃啥好`、`吃点儿啥`、`今天吃什么`、`中午吃啥`、`早饭吃啥`、
  `晚上吃啥`、`宵夜吃啥`、`食乜嘢`、`食咩`、`吃啥子`、`呷么子`、`咥啥`、`整点啥`。
- 时段词表 `PERIOD_WORDS`：早餐/早饭/早上/早晨/清早/早点 → breakfast；午餐/午饭/中饭/中午 → lunch；
  晚餐/晚饭/傍晚/晚上 → dinner；夜宵/宵夜/半夜/深夜 → latenight；今天/今日/今儿/现在 → 交给 default_meal。
- 只发图的口语变体：`来张食物图`、`来一张食物图`、`发张食物图`、`发一张食物图`、`随机食物图`、`看食物图`、`来张食物图片`。

### 变更
- 两条旧契约改成正例：`吃点什么呢`、`今天吃什么` 现在会回一道菜（此前刻意沉默）。
  仍保持沉默的：`我想吃点什么`、`吃点什么吧好不好`、`吃饭`、`菜单`、`//吃点什么`。

### 修复（独立审计 audit-eat-variants 的三项一般）
- 单字 `么` 误伤：`吃么？`（＝吃吗）此前会被当在问吃什么。已从疑问词里删掉单字 `么`，保留 `么子`。
- 闸门与解析不一致（旧有）：`strip_prefix` 两端都剥标点、而闸门只容前导空白，`。吃啥` 这类会出现
  「parse 能解、闸门拦掉」。改用 `rstrip` 只剥尾随标点。
- 前导空白二次回溯（旧有，被新分支放大约 6×）：`^[\s\u3000]*[/／]?[\s\u3000]*` 两颗歧义星号，
  10KB 空格实测 4528ms → 1.1ms（改成 `^[\s\u3000]*(?:[/／][\s\u3000]*)?`）。

### 测试
- 新增 `tests/test_command_variants.py`（89 条）：变体正例、闸门/解析一致、沉默负例、时段映射、长空白不回溯。
- `tests/test_commands.py` 同步两条旧契约并补 3 条 handler 端到端用例。
- 用例 545 → 635。变异 8 条全红（闸门去变体 / parse 不走路 / 去语气词 / 去方言动词 / 去 ^ 锚点 /
  加回单字么 / 改回 strip / 改回两颗星号）。

> 审计：audit-eat-variants2 · 可发布（首轮 audit-eat-variants 判需先修 3 项一般，已全部修完；三条修复各配变异回退即红）

## [0.1.3] - 2026-12-09

只动发布门禁，插件行为不变。

### 修复
- **`check_pushed.py` 的 tag 判据比它想守的更严**：原规则要求 `v<version>` 必须
  **指向 HEAD**。可是发版之后再补 `HANDOFF.md`、改 `tools/*.py` 是正常流程，这些
  根本不进产物，产物与 tag 那版逐字节等价，却被判成「没发版」——唯一解法是挪动
  已发布的 tag，而规范明令禁止挪 tag。实测就是这样卡住的。
  改为：tag 允许落在 HEAD 的祖先上，但**祖先到 HEAD 的改动必须全部落在发布白名单
  之外**（白名单从 `release.sh` 的 `REQUIRED_PATHS` / `OPTIONAL_PATHS` 解析，不另
  抄一份，否则必然漂）。只要动过 `src/`、`main.py`、`pages/`、`data/` 任何一处，
  仍然判红要求升版重发——这才是这条判据真正要守的东西。
- **`git fetch` 会永久挂住**：DNS 被污染或线路抖动时，`fetch` 没有超时就一直等，
  门禁看起来还在跑，其实早该判红。本机实测 90s 都没返回，而同一条网络 `git push`
  和 `gh api` 都通。现在每次 git 调用都带超时并强制 HTTP/1.1；`fetch` 不通时改用
  已鉴权的 `gh api` 核实远端 sha，两条都不通才 fail-closed（原来的「问不到就拒绝」
  语义不变）。

### 新增
- `tests/test_release_gate.py` 新增 6 条：tag 之后只补文档要放行；改 `src/picker.py`
  / `main.py` / `pages/manage/app.js` / `data/dishes.json` 四种要分别判红；解析不出
  白名单要 fail-closed。

> 审计：自测 · 可发布（未独立审计，只有变异检验兜底）。
> 545 用例全绿；判据退回「tag 必须在 HEAD 上」→ 6 红，白名单判断取反 → 5 红，复原后全绿。

## [0.1.2] - 2026-12-09

本版是把五轮审计（audit-picker / audit-gate / audit-dishbook / audit-deliver2 /
audit-webui2）的必修项一次修完的收尾版，没有新功能。

### 修复
- **冷却粒度丢了群号**：`cooldown_key` 只按「平台 + 用户」记，同一个人在不同群会
  互相压制——A 群吃完，B 群再问就静默。改为「会话 + 用户」两段叠加；只用会话键
  又会让同群多人共用一个冷却，两个方向都有用例锁住。
- **`recent_window` 超过候选池时避重完全失效**：窗口 ≥ 池大小时「最近记录」把整个
  池子覆盖掉，抽取退化为允许重复，用户看到的是「避重开关像是没生效」。夜宵池只有
  14 道而配置上限是 20，实测连抽 16 次只出 14 个不同 id。现在窗口按池子收敛到
  `len(candidates) - 1`，收敛时打一条去重后的 warning。
- **图库把不是图的东西判成可用**：只验扩展名不验内容，0 字节文件、纯文本冒充的
  `.jpg`、截断到只剩文件头的 JPEG 全部 `available=True`，日志还写「可用 3 条」。
  新增文件头魔数与结尾标记（JPEG 的 `FF D9`、PNG 的 IEND）校验；真实 88 张图零误杀。
- **清单里 `"good.jpg"` 与 `" good.jpg"` 静默合并**：两条元数据里后者悄悄覆盖前者，
  现在合并时打 warning 留痕。
- **`stay_silent()` 会停掉同一事件上其他插件的处理器**：框架的
  `star_request.py` 是 `for handler in activated_handlers: if event.is_stopped(): break`，
  调用 `stop_event()` 会 break 掉后续所有插件。本插件只需要不调 LLM，`suppress_llm()`
  已经置好 `call_llm = False`，`stop_event()` 是多余且有害的。
- **官方通道图片失败时会谎报「文本已发送」**：空文本 + 图片失败的分支照样输出
  「文本已发送」，实际用户什么都没收到。现在按 `clean_text` 区分两种文案。

### 变更
- 发布产物改为**归档内套一层以插件名命名的顶层目录**（名字取自 `metadata.yaml` 的
  `name:`）。此前包根直接摊 `main.py` / `src` / `pages`，`tar xzf -C data/plugins/`
  之后 `main.py` 散落在 `data/plugins/` 下，插件加载不到，而「打包成功」照样打印。
- `tools/release.sh` 新增两道闸：`PROGRESS.md` 还有未勾选项时拒绝打包；工作区不干净
  时拒绝打包。同时禁止 `SKIP_TESTS=1` 与 `SKIP_PUSH_CHECK=1` 同时出现。
- `tools/check_version.py` 加强审计行校验：审计者名字不得与上一版重复；同一版本段里
  多个审计块不得复用同一名字；日期必须是真实且不在未来的 `YYYY-MM-DD`。
- `tools/check_pushed.py` 不再「取不到远端 tag 就当没有」：fetch 失败直接退出 2；
  并要求 metadata 的版本号已经落地成 `v<version>` tag。

### 新增
- 根目录 `conftest.py`：默认把 `ASTRBOT_ROOT` 指到 `mkdtemp()`。此前 11 个测试文件
  单独跑都会把含 dashboard 密码哈希的 `data/cmd_config.json` 写进插件目录。
- 页面契约用例改为**用真 `WebApi` 返回值**比对键集合，并正则抽取 `app.js` 里所有
  `data.xxx` / `dish.xxx` 读取点做双向差集——字段名漂移以前是静默通过。
- 渲染桩新增控件绑定探针：10 个交互控件的监听器必须真的挂上，点击必须真的触发后端
  请求（`btnRoll` 空实现、`filterMeal` 挂错事件都会红）。
- `PROGRESS.md` + `tools/progress.py`：可断点续跑的工作流台账，配合 `release.sh` 的门禁。

> 审计：第四轮（audit-deliver2）· 需先修项已全部修复；第五轮（audit-webui2）· 可发布。
> 545 用例全绿（较 0.1.1 的 482 增 63 条）；反向变异 18 组全部按预期变红；
> `check_test_count` / `check_no_cross_plugin_imports` / `check_version` / `check_pushed`
> / `release.sh` 产物自检 / `node --check` 全绿；产物顶部只有 `astrbot_plugin_eat_what/`。

## [0.1.1] - 2026-12-08

### 修复
- 声明的最低 AstrBot 版本由 `>=4.13.0` 提到实证的 `>=4.26.0`：4.13–4.25 没有
  `astrbot.api.web`，插件会装得上但加载时 `ModuleNotFoundError`，一条指令都用不了。
- README 删去不存在的「删除前可导出备份」承诺：插件没有导出功能，用户菜品是物理
  删除，想留底只能自己复制 `dishes_overlay.json`。
- 管理页标题显式声明，避免 AstrBot 4.30+ 把它显示成目录名 `manage`。

### 新增
- `tests/test_astrbot_version_floor.py`：锁住版本下限，改回 4.13.0 会红。
- `tests/test_readme_honesty.py`：锁住 README 不得声称存在导出/备份功能。

> 审计：终审（audit-final）· 可发布。482 用例全绿；三处反向变异均变红（overlay 落点 2 红 /
> exists-only 回落 6 红 / 迁移标记 3 红）；产物 11.68 MB、8 个 .py 全 644、无密钥无运行期文件；
> 96 菜 / 88 图 / 磁盘三向一致；plugin_data 落点实测正确，删插件目录重解包后用户菜仍在。

## [0.1.0] - 2026-12-08

首个版本。

### 新增
- 指令「吃点什么」：按时段随机推荐一道菜并附图；`default_meal` 可设为智能判断或固定时段。
- 指令「早餐吃点什么」「午餐吃点什么」「晚餐吃点什么」「夜宵吃点什么」：各自从对应时段菜单抽。
- 指令「吃什么菜单」：查看图库统计与可用指令（可在配置里关闭）。
- 消息触发「食物图」：随机发送一张图库内的食物实拍图。
- 内置近百道菜（早餐 / 午餐 / 晚餐 / 夜宵四类），图片随插件分发，离线可用。
- 同会话近期不重复、按用户冷却防刷屏、可关闭图片只发文字。
- AstrBot WebUI「吃点什么」管理页：图库浏览、按时段筛选、添加/隐藏菜品、配置开关、试抽一次。

### 说明
- 图片来自 Wikimedia Commons，逐张登记了许可与作者（见 `data/gallery.json`），随插件分发。
- 支持 QQ 官方机器人（qq_official / qq_official_webhook）与 OneBot v11（aiocqhttp）。

### 修复
- 迁移失败时用户菜单会静默消失：新位置是 0 字节 / 纯空白 / 坏 JSON 且迁移失败
  （只读盘、权限不足、磁盘满）时，`load()` 原先仍去读那个坏的新位置，用户菜一条都读不到。
  现在回落条件的判据是「新位置不存在**或**不可用」，并复用同一个可用性判定；
  「新位置合法但 items 为空」（用户真的清空了）仍然算可用，不会误回落。
- 删掉新位置 `dishes_overlay.json` 后旧数据会自己回来：迁移成功后会在新位置目录写
  `.dishes_overlay.migrated.json` 标记，此后删文件即视为清空，不再从旧位置恢复。
  旧位置文件仍保留作回退副本；若新位置文件只是被写坏（文件还在），仍会从旧位置救回一次。

> 审计：audit-4 复审指出 2 项残留（1 中 / 1 低），本轮已修并复验：
> 问题 1 三种组合（0字节/纯空白/坏JSON × 迁移失败）用户菜均可见；
> 问题 2 选方案 (a)，删新位置后连跑三次启动均不回退。反向验证三次注入均按预期变红
> （exists-only 回落 → 6 红；合法空 items 判不可用 → 3 红；忽略迁移标记 → 3 红）。
> 期间修复了一处本轮自引入的静默 except（诚实性门禁抓出）。
> 审计：首版经六轮审计后发布；历史结论见 git 记录。

