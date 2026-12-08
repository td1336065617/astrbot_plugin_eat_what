# 收尾进度表（中断可续）

> 这个文件是给「做到一半被打断」用的：每完成一项就地把 `[ ]` 改成 `[x]` 并补上验证命令与实测数字。
> 恢复顺序永远是：`git status` → 本文件的第一个 `[ ]` → 跑该行给出的验证命令。
> 最后一项做完后本文件可删除（内容并入 HANDOFF.md）。

基线：HEAD `3a490d7`，版本 `0.1.1` → 目标 `0.1.2`。
跑任何测试前：`export ASTRBOT_ROOT=/tmp/<唯一目录>`（`conftest.py` 已兜底，但显式更稳）。

---

## A. 必修项（来自 5 轮审计）

### A1 audit-deliver2 一般 1：`stay_silent()` 的 `stop_event()` 掐死其他插件
- [x] `src/platform_compat.py` 去掉 `event.stop_event()`，只留 `suppress_llm`
- [x] 改写 4 条把错误语义锁成契约的用例（`test_handler_unmatched_text_stays_silent` / `test_handler_cooldown_second_message_is_silent` / `test_handler_without_router_stays_silent` / `test_silent_path_is_stopped_with_empty_chain`）
- [x] 新增 `test_stay_silent_does_not_block_other_plugins_handlers`（模拟框架调度循环）
- [x] 反向验证：把 `stop_event()` 加回去 → **6 条变红**

### A2 audit-deliver2 一般 2：官方通道空文本 + 图发失败时日志谎报「文本已发送」
- [x] `src/platform_compat.py` 该分支加 `clean_text` 判断，空文本走「零响应」文案
- [x] 补一条用例：`deliver(text="", image_path=坏图)` 且 `send` 抛异常 → 日志不含「文本已发送」
- [x] 反向验证：去掉 `clean_text` 判断 → **1 条变红**

### A3 audit-webui2 一般：门禁对「事件绑定失效」零检测力
（实测：`bind()` 里 18 处 `addEventListener` 全部跳过 → 桩仍 `thrown=null / rows=12 / navVersion=v9.9.9`，`pytest test_page_contract.py` 仍 **39 passed**）
- [x] `tests/page_render_stub.js` 的 `Element` 加 `change()` / `dispatch(type)` / `listenerCount(type)`
- [x] 桩输出新增 `bindings`（10 个交互控件各绑了几条监听器）与 `interactions`（真派发 btnRoll / btnReload，看是否发起后端请求）
- [x] `tests/test_page_contract.py` 加断言：`bindings` 每项 `listeners >= 1`；`interactions` 的 `callsAfter > callsBefore`；`filterMeal` 必须绑 `change`（4 条新用例）
- [x] 反向验证（三种变异）：`bind()` 跳过全部绑定 → **3 红**；`btnRoll` 处理器改成空函数 → **1 红**；`filterMeal` 绑成 `click` → **2 红**

### A4 audit-webui2 一般：字段名变异不可见
（实测：`web_api.py` 里 `has_image`→`hasimage`、`total`→`total_count`、删掉 `main.py:70 version = __version__`，三次都 **39 passed**）
- [x] 新增 `test_backend_summary_and_dishes_key_sets_are_stable`：用**真 `WebApi`** 跑 `_summary`/`_dishes`，比对键集合快照（`SUMMARY_KEYS` / `DISH_ITEM_KEYS` 等）
- [x] 新增 `test_app_js_reads_exactly_the_keys_the_backend_returns`：正则抽 `app.js` 里所有 `data.xxx` / `dish.xxx` 读取点，与后端真实键做**双向差集**
- [x] 反向验证（三种变异）：`has_image`→`hasimage` → **2 红**；`total`→`total_count` → **1 红**；删 `summary.version` → **3 红**（改前三次都是 39 passed）

### A5 audit-picker 严重 1：冷却 key 不含群号，同平台多群互相压制
- [x] `src/commands.py` `cooldown_key` 改为 `f"{session_key}:uid:{user_id}"`（会话 + 用户两段叠加；只用 `session_key` 会让同群多人共用一个冷却，也测过）
- [x] 同步改 `_conf_schema.json` / `README.md` / `intro.md`（写明粒度是「群 + 用户」）
- [x] 补用例 `test_cooldown_is_per_group_not_per_user` / `test_cooldown_is_per_user_not_per_group`
- [x] 反向验证：退回 `platform:uid`（少群号）→ **1 红**；只留 `session_key`（少用户号）→ **2 红**

### A6 audit-picker 严重 2：`recent_window` 可大于池子大小
（`RECENT_WINDOW_MAX = 20`，但 latenight 池只有 14 道；`recent_window=20` 时避重逻辑让候选集空掉）
- [x] `src/picker.py` 新增 `_effective_window()`：窗口收敛到 `len(candidates) - 1`，并在超限时打 `warning`（**同一组参数只报一次**——不去重时 60 次抽菜打 60 条）
- [x] `_conf_schema.json` 的 `recent_window` hint 写明上限随池子收敛
- [x] 补 4 条用例：窗口 20 > 池 6 时连抽 6 次全不重复 / 告警只 1 条 / 窗口小于池时不被改动 / 数据层抛异常时不崩
- [x] 反向验证：去掉 `_effective_window` 调用 → **1 红**
- 实测：latenight 池 14、`recent_window=20`，修复前连抽 16 次只出 14 个 id 后开始重复；修复后每 14 抽去重都是 14

### A7 audit-dishbook 一般 4：11/11 个测试文件单独跑都会把含密钥的 `cmd_config.json` 写进插件目录
- [x] 新增 `conftest.py`（`os.environ.setdefault("ASTRBOT_ROOT", tempfile.mkdtemp())`）
- [x] 逐文件实测：11 个测试文件单独跑，插件 `data/` 零污染
- [x] 两条守门用例：`conftest.py` 必须存在且用 `setdefault` 设 `ASTRBOT_ROOT`；并用子进程举证「没有该变量时数据路径确实落到 cwd」。删掉 `conftest.py` → **1 红**

### A8 audit-picker 一般 4/5：`Gallery.load()` 不校验文件内容
（0 字节 / 文本 / 截断 JPEG 全部 `available=True`；`strip()` 会把 `"good.jpg"` 与 `" good.jpg"` 静默合并）
- [x] `src/gallery.py` 新增 `_check_image_content()`（0 字节 / 文件头魔数）与 `_check_image_tail()`（JPEG 的 `FF D9`、PNG 的 IEND）——**只查文件头挡不住截断文件**，截断到只剩文件头的 JPEG 魔数完全合法
- [x] `strip()` 把 `"good.jpg"` 与 `" good.jpg"` 折成同一键时打 `warning`
- [x] 补 7 条用例：0 字节 / 纯文本 / 截断 JPEG / 无 IEND 的 PNG / 假 RIFF 全部不可用；合法图不误杀；**真实 88 张图必须全部可用**
- [x] 反向验证：去掉内容校验 → **5 红**；只去尾部校验留头部 → **2 红**；去掉合并告警 → **1 红**
- 实测：修前 3 种坏文件全部 `available=True`；修后全 `False`，真实图库仍 88/88
- 连带修复：`tests/` 里 5 处只写文件头的假 JPEG 夹具统一收敛到 `conftest.fake_image()`

## B. 门禁与文档

- [x] `tools/check_version.py`：审计行必须带日期（真实日期、不许未来）、多段审计块的最后一段不得复用前面的审计者名、同名审计者不得跨版本复用、同段「需先修 + 可发布」并列判红（「已修复」等标记词元豁免）
- [x] `tools/check_pushed.py`：先 `fetch`、远端不可达 exit 2（不再 fail-open）、当前 metadata 版本必须已打成指向 HEAD 的 `v<version>` tag
- [x] `tools/release.sh`：dirty-tree 门禁（4.5/6）、`SKIP_TESTS=1` 与 `SKIP_PUSH_CHECK=1` 组合拒跑（需显式 `ALLOW_ALL_SKIPS=1`）
- [x] `HANDOFF.md`：删掉会泄漏 `cmd_config.json` 的手写 `cp -a ... data` 清单，改为只走 `release.sh`；指令清单改为从 `ALL_COMMANDS` 取（原文多写不存在的「帮助」、漏了「来个食物图」）；文件数改为 109；示例代码修成能跑（`Gallery(Path('assets'), ...)`、`len(g.available_files())`）
- [x] `tests/.test-count-baseline.json` 更新到 536（后续又加到 539，已再同步）
- [x] `tools/release.sh` 产物改为 `tar czf ... -C "$PKG_ROOT" "$PLUGIN_NAME"`，插件名取自 `metadata.yaml` 的 `name:`（不是仓库目录名）；`verify_package.sh` 新增顶层目录断言并接受期望名参数
- [x] 补 3 条用例：包根摊文件 → 红；两个并列顶层目录 → 红；传错期望名 → 红
- [x] 反向验证：`release.sh` 退回包根摊文件 → **3 红**

## C. 发布

- [x] 三处版本号 0.1.1 → 0.1.2（`metadata.yaml` / `main.py` / `CHANGELOG.md`）
- [x] `CHANGELOG.md` 写 0.1.2 段，审计行命名本轮审计者（`audit-deliver2` / `audit-webui2`）
- [ ] 全量门禁：`pytest` / `check_test_count.py` / `check_no_cross_plugin_imports.py` / `check_version.py` / `check_pushed.py` / `release.sh`（含产物自检）/ `node --check`
- [x] `git commit` `8a83e43` + `git push origin master`
- [x] 打 `v0.1.2` tag（指向 `8a83e43`，未动 `v0.1.0`/`v0.1.1`）并推 tag
- [ ] `gh release create v0.1.2`

<!-- before-deploy -->

## D. 部署与生效验证（三项都要，缺一项不算生效）

> 以下各项都要拿到打包好的产物才能做，因此打包门禁不把它们算作阻碍。

- [ ] 部署到生产机（`ssh_upload` 上传 → 备份旧目录 → 解包 → 重启）

- [ ] 日志里版本号是 `0.1.2`
- [ ] 进程启动时间是重启之后（`systemctl show -p ActiveEnterTimestamp`）
- [ ] 真实输入能复现（OneBot yield 出图文、QQ 官方 `await send`、非指令静默）
- [ ] 生产机 `node --check pages/manage/app.js`（node v24.15.0）
- [ ] 管理页真实渲染（版本号显示 0.1.2）

## E. 收尾

- [ ] 重写 `HANDOFF.md`（基于 0.1.2 那个提交、状态清空、后续待办只剩真待办）
- [ ] 删掉本文件
