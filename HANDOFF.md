# 交接文档：吃点什么 v0.2.0

> 写于 2026-12-09 01:15。本文档记录**当前是什么状态**、**怎么自己验证**、**还剩什么真待办**。
> v0.1.1 那份里列的「必须收尾的 4 件事」已全部做完，本文不重复历史。

---

## 一、项目在哪

| 项 | 值 |
|---|---|
| 本地仓库 | `/home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what` |
| 远端 | https://github.com/td1336065617/astrbot_plugin_eat_what |
| 生产机 | SSH 别名 `txyun`（49.232.95.208，用户 ubuntu，需 `sudo -n`） |
| 生产插件目录 | `/root/AstrBot/data/plugins/astrbot_plugin_eat_what` |
| 宿主 AstrBot | 4.30.3，systemd `astrbot.service`，面板 3322 |
| 本地测试用 Python | `/home/fsptd/文档/ChatGPT/.venv/bin/python`（内含真 AstrBot 4.28.1） |

**跑任何测试前必须** `export ASTRBOT_ROOT=/tmp/<随便一个独立目录>`。
根目录 `conftest.py` 已经会在没设时兜一个 `mkdtemp()`，但显式设更稳，且能让你知道数据落哪。

---

## 二、当前状态（一句话）

0.2.0 已发版、已推 GitHub、已有 Release、生产机**已跑 0.2.0 并实测生效**（日志版本、进程启动时间、真实事件三条都核过）。本轮加了方言/短语/多关键词整句变体匹配；两轮独立审计（audit-eat-variants → audit-eat-variants2）闭环；636 用例全绿。

| 项 | 值 |
|---|---|
| 发布提交 | `11b7a37`（tag 后 `e7dba75` 补修 check_pushed，不进产物） |
| tag | `v0.2.0` → `11b7a37`（`v0.1.0`→`960776d`、`v0.1.1`→`dccfe1c`、`v0.1.2`→`8a83e43`、`v0.1.3`→`22b4100` 均未动） |
| Release | https://github.com/td1336065617/astrbot_plugin_eat_what/releases/tag/v0.2.0 |
| 产物 | `/tmp/eatwhat-0.2.0.tgz`，11,695,425 B，109 个文件条目，归档顶部只有 `astrbot_plugin_eat_what/` |
| 生产 PID / 启动 | 3619719 / `Fri Dec 18 15:48:31 2026` |

---

## 二·五、0.2.0 改了什么（方言 / 短语 / 多关键词变体）

- 整句变体语法：可选时段词（`PERIOD_WORDS`）+ `吃|食|呷|咥|啖|整` + 可选量词 + `什么|啥|啥子|乜嘢|咩|么子` + 可选「好」+ 语气词；
- `COMMAND_PATTERN` 与 `parse_command` **两道门同时放行**（只改一个等于没实现，`@filter.regex` 先把消息拦掉）；
- 两条旧契约故意改成正例：`吃点什么呢`、`今天吃什么`（之前刻意沉默）；
- 仍沉默：`我想吃点什么`、`吃点什么吧好不好`、`吃饭`、`菜单`、`//吃点什么`；
- 审计 audit-eat-variants 判「需先修」三项一般，已修并配变异：单字 `么` 误伤 `吃么？` /
  前导标点闸门与解析不一致（`strip` 改 `rstrip`） / 前导空白二次回溯（10KB 空格 4528ms → 1.1ms）；
- audit-eat-variants2 复核：可发布；
- 用例 545 → 636（新增 `tests/test_command_variants.py` 89 条 + handler 端到端 3 条 + gh 兜底 1 条）；
- 发布时顺手修 `tools/check_pushed.py`：gh API 兜底分支 `upstream` 未定义会 UnboundLocalError（`e7dba75`，tag 之后，不进产物）；
- 上线前备份：`/root/plugin_backups/astrbot_plugin_eat_what.bak-20261218_154823`。

---

## 三、0.1.3 改了什么（只动门禁）

判据原本要求 `v<version>` tag **指向 HEAD**。可发版之后再补 `HANDOFF.md`、改 `tools/*.py`
是正常流程——这些根本不进产物，产物与 tag 那版逐字节等价——却被判成「没发版」。唯一解法
是挪动已发布的 tag，而规范禁止挪 tag。这次就是这么卡住的：`v0.1.2` 指向 `8a83e43`，
之后只有 `HANDOFF.md` / `PROGRESS.md` / `tools/*.py` 四个文件变过，门禁照样判红。

改成：tag 允许落在 HEAD 的祖先上，但**祖先到 HEAD 的改动必须全部落在发布白名单之外**。
白名单从 `release.sh` 的 `REQUIRED_PATHS` / `OPTIONAL_PATHS` 解析，不另抄一份（抄了就
会漂，漂了这条判据就会放过「改了 `src/` 但 tag 落在旧提交」）。只要动过 `src/`、
`main.py`、`pages/`、`data/` 任何一处，仍然判红要求升版重发。

顺带修了另一件：`git fetch` 没有超时，DNS 被污染时**永久挂住**（本机实测 90s 都没返回），
门禁看起来还在跑，其实早该判红。现在每次 git 调用都带超时并强制 HTTP/1.1；`fetch`
不通时改用已鉴权的 `gh api` 核实远端 sha，两条都不通才 fail-closed。

> 注意第一版实现把白名单判断写反了（`_paths_outside_whitelist` 当成 `inside` 用），
> 结果「只改文档」被判红。这正好说明为什么这段必须有正反两组用例。

## 四、0.1.2 修掉的五处行为缺陷

这几条是审计挖出来的，都是**静默**错——不报错、日志还写着正常，所以配了反向变异用例。

### 1. 冷却粒度丢了群号

`cooldown_key` 原本只取「平台 + 用户」，同一个人在不同群共用一个冷却窗口：A 群吃完，B 群再问就静默不回。
但只用会话键又会反过来——同群多人共用一个冷却（甲吃完乙再问也静默）。所以现在是**会话 + 用户**两段叠加：

```python
cooldown_key = f"{session_key}:uid:{user_id}" if user_id else session_key
```

用例 `test_cooldown_is_per_group_not_per_user` / `test_cooldown_is_per_user_not_per_group` 两个方向都锁住。
退回 `platform:uid` → 1 红；只留 `session_key` → 2 红。

### 2. `recent_window` 超过候选池时避重完全失效

窗口 ≥ 池大小时，「最近记录」把整个池子覆盖，抽取退化成「允许重复」。夜宵池只有 14 道而配置上限是 20，实测连抽 16 次只出 14 个不同 id。用户看到的是「避重开关像是没生效」。

`src/picker.py` 的 `_effective_window()` 把窗口收敛到 `len(candidates) - 1`，超限时打 warning——**同一组参数只报一次**（不去重时 60 次抽菜打 60 条同样的 WARNING）。
修后每 14 抽去重都是 14。

### 3. 图库把不是图的东西判成可用

原来只验扩展名。0 字节文件、纯文本冒充的 `.jpg`、截断到只剩文件头的 JPEG 全部 `available=True`，日志还写「图库加载完成：3 条，可用 3 条」。

现在 `_check_image_content()` 验文件头魔数、`_check_image_tail()` 验结尾标记（JPEG 的 `FF D9`、PNG 的 IEND）。**只验文件头挡不住截断**——截断到只剩文件头的 JPEG 魔数完全合法，所以必须查结尾。
真实 88 张图零误杀（有用例 `test_real_gallery_is_fully_available` 守着）。
连带把 `tests/` 里 5 处只写文件头的假 JPEG 夹具收敛到 `conftest.fake_image()`。

### 4. `stay_silent()` 会停掉同一事件上其他插件的处理器

框架 `pipeline/process_stage/method/star_request.py` 是：

```python
for handler in activated_handlers:
    if event.is_stopped():
        break
```

所以 `stop_event()` 会 break 掉后续**所有插件**的 handler。本插件只需要不调 LLM，而 `suppress_llm()` 已经置好 `call_llm = False`，`stop_event()` 多余且有害。已删。
（`_send_official` 里那处 `stop_event()` 是对的，它在本插件自己发完之后调，保留。）

### 5. 官方通道图片失败时会谎报「文本已发送」

空文本 + 图片失败的分支照样输出「文本已发送」，实际用户什么都没收到。现在按 `clean_text` 区分：有文本才说「文本已发送」，没文本就说「零响应：没有文本可兜底」。

---

## 五、发布门禁（都跑过的，不是自述）

| 门禁 | 结果 |
|---|---|
| `pytest tests -q` | **545 passed** |
| `tools/check_test_count.py .` | 545 ≥ 基线 545 |
| `tools/check_no_cross_plugin_imports.py .` | 29 个文件，0 命中 |
| `tools/check_version.py .` | 三处 0.1.2 一致 + 审计行「可发布」 |
| `tools/check_pushed.py --path .` | OK（master 同步 + `v0.1.2` 已在远端） |
| `tools/verify_package.sh`（release.sh 5.5/6） | 顶层 `astrbot_plugin_eat_what/`、115 条目、8 个 `.py` 全 644、无密钥、无运行期文件 |
| `node --check pages/manage/app.js` | OK |

打包**只许走 `release.sh`**，不要手写 `cp` 清单：

```bash
cd /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what
export ASTRBOT_ROOT=/tmp/verify_root
PYTHON=/home/fsptd/文档/ChatGPT/.venv/bin/python OUT=/tmp/pkg.tgz bash tools/release.sh
```

`release.sh` 现在有这些闸（都验证过会拦）：
- `PROGRESS.md` 还有未完成项 → 拒绝打包（`<!-- before-deploy -->` 以下的不算，那些要拿到产物才能做）；
- 工作区有未提交改动 → 拒绝打包；
- `SKIP_TESTS=1` 与 `SKIP_PUSH_CHECK=1` 同时出现 → 拒绝（等于全部门禁失效）；
- 产物顶层目录不是 `metadata.yaml` 的 `name:` → 拒绝。

`check_pushed.py` 对 tag 的判据值得单独说：**tag 允许落在 HEAD 的祖先上，但祖先到 HEAD
之间的改动必须全在发布白名单之外**（白名单从 `release.sh` 的 `REQUIRED_PATHS` /
`OPTIONAL_PATHS` 解析，不另抄一份）。理由是发版之后补 `HANDOFF.md`、改 `tools/*.py`
是常态，这些不进产物，产物与 tag 逐字节等价；而只要动过 `src/`、`main.py`、`pages/`、
`data/` 里任何一处，就判红要求升版重发。判据写死成「tag 必须指向 HEAD」会把前者误判成
没发版，逼人去挪已发布的 tag。

`fetch` 不通时它会用已鉴权的 `gh api` 核实远端 sha，两条都不通才 fail-closed。

`PACKAGE_ONLY=1` 只跳过「发布判定」（进度表、测试段），打包与产物自检照跑。
它**不**跳过工作区干净检查——要跳得显式 `SKIP_DIRTY_CHECK=1`。

---

## 六、怎么自己验证（别信文档，自己跑）

```bash
cd /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what
export ASTRBOT_ROOT=/tmp/verify_root
PY=/home/fsptd/文档/ChatGPT/.venv/bin/python

$PY -m pytest tests -q
$PY tools/check_test_count.py .
$PY tools/check_no_cross_plugin_imports.py .
$PY tools/check_version.py .
$PY tools/check_pushed.py --path .
node --check pages/manage/app.js

# 真实数据层（不是 mock）
$PY - <<'PY'
import sys; sys.path.insert(0, '.')
from pathlib import Path
from src.dishbook import DishBook
from src.gallery import Gallery
b = DishBook(Path('.'), Path('data')); b.load()
# Gallery 第一个参数是 **assets 目录**（不是插件根）。传错会把 88 张图全判成
# 「文件不存在」，图库可用 0 条。
g = Gallery(Path('assets'), Path('data')); g.load()
print('菜品', len(b.all_dishes()), '图库可用', len(g.available_files()))
PY
```

**变异检验**（判断用例是不是真能拦住回退，别只看绿）：

```bash
cp -a /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what /tmp/mut && cd /tmp/mut
export ASTRBOT_ROOT=/tmp/mut_root && mkdir -p /tmp/mut_root
$PY -m pytest tests -q   # 先确认基线全绿，再改
```

0.1.2 验过的关键变异：

| 回退什么 | 应红 |
|---|---|
| `cooldown_key` 退回 `platform:uid` | 1 |
| `cooldown_key` 只留 `session_key` | 2 |
| 去掉 `_effective_window()` 调用 | 1 |
| 去掉图库内容校验 | 5 |
| 只去尾部校验（留头部） | 2 |
| 去掉 `strip()` 合并告警 | 1 |
| `has_image` → `hasimage` | 2 |
| `total` → `total_count` | 1 |
| 删掉 `summary.version` | 3 |
| 所有控件绑定跳过 | 3 |
| `btnRoll` 空实现 | 1 |
| `filterMeal` 绑错事件 | 2 |
| 恢复 `stay_silent()` 里的 `stop_event()` | 6 |
| 去掉官方通道 `clean_text` 判断 | 1 |
| `release.sh` 退回包根摊文件 | 3 |
| `check_pushed` 判据退回「tag 必须在 HEAD 上」 | 6 |
| `check_pushed` 白名单判断取反 | 5 |
| 删掉根 `conftest.py` | 1 |

---

## 七、生产机操作手册

**备份必须移出 `plugins/`**。这条是这次踩出来的：备份目录叫 `astrbot_plugin_eat_what.bak-<时间戳>` 时，AstrBot 把它当插件扫到并尝试加载，日志刷出

```
Failed to import plugin astrbot_plugin_eat_what.bak-20261209_004122:
No module named 'data.plugins.astrbot_plugin_eat_what.bak-20261209_004122'
```

正确的备份位置是 `/root/plugin_backups/`。

```bash
# 1. 上传（bash 里的 ssh txyun 解析不了，别名只在 ssh_* 工具里可见）
```
```
ssh_upload(alias="txyun", localPath="/tmp/pkg.tgz", remotePath="/tmp/pkg.tgz")
```
```bash
# 2. 备份到 plugins/ 之外
sudo -n mkdir -p /root/plugin_backups
sudo -n cp -a /root/AstrBot/data/plugins/astrbot_plugin_eat_what \
     /root/plugin_backups/astrbot_plugin_eat_what.bak-$(date +%Y%m%d_%H%M%S)

# 3. 解包 + 清旧 pyc + 权限
sudo -n tar xzf /tmp/pkg.tgz -C /root/AstrBot/data/plugins/
sudo -n find /root/AstrBot/data/plugins/astrbot_plugin_eat_what -name __pycache__ -type d -exec rm -rf {} +
sudo -n chown -R ubuntu:netdev /root/AstrBot/data/plugins/astrbot_plugin_eat_what

# 4. 重启（可能要等 1 分钟：别的插件偶尔会拖住 SIGTERM）
sudo -n systemctl restart astrbot.service
sleep 12 && sudo -n systemctl is-active astrbot.service
```

**部署成功的判据不是 `is-active`**，是日志里这一行：

```
吃点什么已就绪：菜品 96 道（breakfast 28、lunch 31、dinner 23、latenight 14），图库 88/88 可用
```

还有 `Plugin astrbot_plugin_eat_what (0.1.2)` —— 版本号在括号里。

生产机上跑真实框架对象验事件（这次就是这么验的，脚本在 `/tmp/probe_event.py` 的写法）：

```python
# 关键点：EatWhat 用 __new__ 跳过 Star 装配，但 router 要自己补
from src.commands import CommandRouter
p.router = CommandRouter(dishbook=..., gallery=..., recent=...,
                         cooldown=..., config_provider=lambda: p.config)
# handle_command 产出的是 MessageEventResult，链要从 .chain 取
async for res in p.handle_command(event):
    chain = res.chain      # ['Plain', 'Image']
```

0.1.2 实测：`吃点什么` → yield 1 条 `['Plain', 'Image']`（文本「午餐就吃「糖醋排骨」吧」+ 图）；非指令文本 → yield 0 条且 `call_llm=True`、`is_stopped()=False`。

---

## 八、架构速查

```
main.py                  入口，__version__、EatWhat(Star)、单 handler、初始化 router/gallery/dishbook
src/commands.py          指令解析、时段判定、渲染、CommandRouter、RECENT_WINDOW_MIN=1 / MAX=20
src/platform_compat.py   通道判定、图文链构造、_readable_image 三重校验、truncate_for_log、deliver
src/dishbook.py          菜品数据、overlay 迁移与原子写、隐藏/移除
src/gallery.py           图库索引、image_path（唯一合法取图入口）、坏键隔离、内容与结尾校验
src/picker.py            选菜策略（轮转、冷却）、_effective_window
src/web_routes.py        8 条路由定义
src/web_api.py           路由实现、thumb 缩略图（base64 data URI，240px / q70 / 64 条缓存）
pages/manage/            管理页 index.html + app.js + style.css
data/dishes.json         96 道菜
data/gallery.json        88 条图库索引
tests/fixtures/          dish_plan.json（只给测试核对 96 道菜的构成，运行期用不到）
assets/foods/*.jpg       88 张图
```

**三个框架坑，改代码前必读**：

1. 页面不能引用 `../../assets/*`——宿主 `plugin_page_service.py` 有 `relative_to(page_root)` 校验，会拒绝。取图必须走后端 `thumb` 端点返回 base64。
2. `Image.fromFileSystem()` 不校验文件存在（只 `resolve(strict=False)`），发送前必须自己 `is_file() + os.access(R_OK)`。
3. 插件 `stop_event()` 会 break 掉同一事件上**所有**后续插件。只想不调 LLM 就用 `suppress_llm()`。

---

## 九、剩下的真待办

按优先级：

1. **`pages/manage/index.html` 的版本号仍是硬编码 `v0.1.0`**。页面已能通过 `_summary()` 拿到 `version: 0.1.2`，把标题栏那处改成从后端读即可。目前没有用例锁它，下版本必然再漂。**这是唯一还在线的显示问题。**
2. `_conf_schema.json` 的开关叫「吃货菜单」，`hint` 里写「吃什么菜单」，前后不一致。
3. 想扩图库的话，`tools/fetch_images.py` 有抓取逻辑（Wikimedia Commons，UA + 1.2s 间隔 + 429 退避），当前冻结在 88 张。

---

## 十、踩过的坑（别重演）

1. **不设 `ASTRBOT_ROOT` 就跑测试** → `cmd_config.json`（真实密钥与面板密码哈希）写进插件目录。根 `conftest.py` 已兜住，但别依赖它。
2. **只跑测试不做变异** → 不知道用例是不是真能拦住回退。这次 16 组变异里，有好几处修完原本是「全绿但零覆盖」。
3. **信「子代理说修好了」** → 审计结论只有复审者能下。`check_version.py` 现在硬拦：审计者不得与上一版同名，同段多个审计块也不得复用名字。
4. **备份目录留在 `plugins/` 下** → 被当插件扫描，日志刷 `ModuleNotFoundError`（第七节）。
5. **`ssh` 别名** → 只在 `ssh_*` 工具里可见，bash 的 `ssh txyun` 报 `Could not resolve hostname`。
6. **`/root` 是 700** → 以 `ubuntu` 身份 `node --check /root/AstrBot/...` 会报 `Cannot find module`（看着像文件不存在，其实是没权限读）。加 `sudo -n`。
7. **`PROGRESS.md` 走完就该删** —— 它是停机恢复用的台账，留着会被 `release.sh` 当成「这版没做完」。
