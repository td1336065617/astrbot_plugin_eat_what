# 交接文档：吃点什么 v0.1.1

> 写于 2026-12-08 22:30。上一任 agent 因频繁中断被撤换，本文档记录**已完成的**、**待完成的**、**怎么看它是不是真的**。

---

## 一、项目在哪

| 项 | 值 |
|---|---|
| 本地仓库 | `/home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what` |
| 远端 | https://github.com/td1336065617/astrbot_plugin_eat_what |
| 生产机 | SSH 别名 `txyun`（49.232.95.208，用户 ubuntu，需 `sudo -n`） |
| 生产插件目录 | `/root/AstrBot/data/plugins/astrbot_plugin_eat_what` |
| 宿主 AstrBot | 4.30.3，systemd `astrbot.service` |
| 本地测试用 Python | `/home/fsptd/文档/ChatGPT/.venv/bin/python`（内含真 AstrBot 4.28.1） |

**跑任何测试前必须** `export ASTRBOT_ROOT=/tmp/<随便一个独立目录>`。不设的话 AstrBot 会把 `data/cmd_config.json`（含真实 API key 与面板密码哈希）写进插件目录。

---

## 二、当前状态（一句话）

功能完整、用例全绿（条数以 `python tools/check_test_count.py .` 的输出为准，基线落 `tests/.test-count-baseline.json`）、已推 GitHub、生产机已跑起来。**但生产机装的是中间态版本，且 v0.1.1 的 tag 指向了一个不含 README 修复的旧提交。** 下一位先做第三节的「必须收尾的 4 件事」。

---

## 三、必须收尾的 4 件事

### 1. 生产机版本号不一致（最需要修）

生产机实测：

```
metadata.yaml  version: 0.1.1
main.py        __version__ = "0.1.0"     ← 不一致
README.md      仍含「导出备份」承诺        ← 未修
```

原因是部署时本地正处于中间态。修法：本地重新打包 → 上传 → 解包覆盖 → `systemctl restart astrbot` → 看日志确认 `吃点什么已就绪`。

### 2. v0.1.1 的 tag 落后一次提交

`v0.1.1` 指向 `dccfe1c`，而 HEAD 是 `0440baf`（补了 README 修复 + CHANGELOG + 新测试）。`dccfe1c` 已含版本下限修复与对应测试，只缺 README 那处。

**不要 force push 覆盖 tag**（技能规范：tag 不可覆盖）。二选一：
- 打新 tag `v0.1.2` 指向 HEAD；
- 或认定 `v0.1.1` 就是当前发布点，把 banner 里说清楚。

### 3. GitHub Release 还没发

`gh release list` 为空。tag 有了但没 Release。发布命令：

```bash
cd /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what
gh release create v0.1.2 --title "吃点什么 v0.1.2" --notes-file CHANGELOG.md
```

### 4. 两个「建议级」问题未处理

- `pages/manage/index.html:18` 硬编码 `v0.1.0`，且无用例锁。下版本必然漂移。
- `_conf_schema.json:40` 开关叫「吃货菜单」，`hint` 里写「吃什么菜单」，前后不一致。

---

## 四、已完成的部分（都被实测过，不是自述）

### 功能

- 指令 9 条，**以代码为准**（手抄过一次，多写了不存在的「帮助」、漏了「来个食物图」）：

  ```bash
  python -c "from src.commands import ALL_COMMANDS; print(' / '.join(ALL_COMMANDS))"
  # 吃点什么 / 早餐吃点什么 / 午餐吃点什么 / 晚餐吃点什么 / 夜宵吃点什么 /
  # 吃什么菜单 / 食物图 / 来个食物图 / 食物图片
  ```

  前导 `/` 或 `／` 可带可不带。**没有「帮助」指令**（`parse_command('帮助')` 返回 `None`）。
- 时段（Asia/Shanghai）：05–10 早餐、10–15 午餐、15–21 晚餐、21–05 夜宵。
- 菜品 96 道，其中 88 道有图，8 道无图（`chuanchuanxiang` / `ganguoniuwa` / `jiaozi` / `jidanguanbing` / `shouzhuabing` / `suanlatudousi` / `zhachuan` / `zhuduji`）。
- 图片 88 张全部本地分发（11,622,762 B，最大 `dapanji.jpg` 201,413 B，最小 `luwei.jpg` 22,002 B），离线可用。
- WebUI 管理页：概览 / 按分类浏览 / 加菜 / 隐藏或移除 / 改 7 项设置 / 试抽一次。8 条后端路由。
- 同群轮转不重复、冷却防刷屏、可只发文字、可关图。

### 跨平台发送

- OneBot（`aiocqhttp`）：`yield` 结果交给框架发，不调 `stop_event()`。
- QQ 官方（`qq_official` / `qq_official_webhook`）：逐组件 `await event.send()`，返回 `None`。
- 生产机实测（真实 `AstrMessageEvent`）：

```
吃点什么          [aiocqhttp]   yield=1 链=[Plain, Image]
早餐吃点什么       [aiocqhttp]   yield=1 链=[Plain, Image]
午餐吃点什么       [aiocqhttp]   yield=1 链=[Plain, Image]
晚餐吃点什么       [aiocqhttp]   yield=1 链=[Plain, Image]
夜宵吃点什么       [aiocqhttp]   yield=1 链=[Plain, Image]
/吃点什么         [aiocqhttp]   yield=1 链=[Plain, Image]
今天天气不错        [aiocqhttp]   静默（正确）
吃点什么          [qq_official] yield=0 send=[[Plain], [Image]]（逐组件，正确）
```

### 数据安全（这是审计挖得最深的地方，别退回）

1. **用户菜单落在 `plugin_data` 目录，不在插件目录内。** 框架升级会 `remove_dir(plugin_path)` 再解包，放插件目录内必然丢。
   生产机实测：`/root/AstrBot/data/plugin_data/astrbot_plugin_eat_what/dishes_overlay.json`。
2. **迁移是原子的**（临时文件 + `os.replace`），失败会重试。
3. **空/空白/坏 JSON 的新位置判「不可用」**，会重试迁移——曾经这里判「可用」，导致用户旧菜单永久读不到。
4. **迁移失败时 `load()` 回落读旧位置**，不静默丢数据。
5. **`items` 形态要校验**：`{"items": "oops"}` 能 `json.loads` 但读出来 0 道菜，判成可用会把坏数据钉成权威。
6. **迁移成功的标记文件** `.dishes_overlay.migrated.json`：有了它，用户删掉 overlay 就是真清空，不会从旧位置「复活」。

### 发布门禁

| 门禁 | 状态 |
|---|---|
| `pytest tests -q` | 全绿；条数与基线见 `tools/check_test_count.py .` |
| `tools/check_no_cross_plugin_imports.py .` | exit 0 |
| `tools/plugin_argscan.py --plugin .` | exit 0，146 函数，0 告警 |
| `node --check pages/manage/app.js` | exit 0 |
| `tools/check_version.py .` | exit 0（三处版本一致 + 审计行结论可发布） |

打包：产物 11.68 MB，**109 个文件条目**（`tar tzf pkg.tgz | grep -cvE '/$'`；含 7 个目录条目时 `wc -l` 是 116），8 个 `.py` 全部 644（曾是 0600，安装用户≠运行用户时 ImportError），不含 `cmd_config.json` / `dishes_overlay.json` / `t2i_templates` / `temp` / `__pycache__`。

### 版本下限（重要）

`metadata.yaml` 的 `astrbot_version` 是 `>=4.26.0`，不是 `>=4.13.0`。

原因：`src/web_api.py:31` 依赖 `astrbot.api.web`，该模块 **4.26.0 才有**。写成 4.13.0 的话，4.13–4.25 用户装得上、启动即 `ModuleNotFoundError`，一条指令都用不了。这个下限是逐个解包 wheel 核出来的，有 `tests/test_astrbot_version_floor.py` 锁住。

---

## 五、怎么验证（别信文档，自己跑）

```bash
cd /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what
export ASTRBOT_ROOT=/tmp/verify_root

# 五道门禁
/home/fsptd/文档/ChatGPT/.venv/bin/python -m pytest tests -q
/home/fsptd/文档/ChatGPT/.venv/bin/python tools/check_no_cross_plugin_imports.py .
/home/fsptd/文档/ChatGPT/.venv/bin/python tools/plugin_argscan.py --plugin .
node --check pages/manage/app.js
/home/fsptd/文档/ChatGPT/.venv/bin/python tools/check_version.py .

# 打包（不推送）
PACKAGE_ONLY=1 bash tools/release.sh

# 真实框架加载（不是 mock）
/home/fsptd/文档/ChatGPT/.venv/bin/python - <<'PY'
import asyncio, json, sys
sys.path.insert(0, '.')
from src.dishbook import DishBook
from src.gallery import Gallery
from pathlib import Path
b = DishBook(Path('.'), Path('data')); b.load()
# Gallery 第一个参数是 **assets 目录**（不是插件根）。传错会把 88 张图全判成
# 「文件不存在」，图库可用 0 条——这正是这段示例原先跑出来的结果。
g = Gallery(Path('assets'), Path('data')); g.load()
print('菜品', len(b.all_dishes()), '图库可用', len(g.available_files()))
PY
```

**变异检验**（判断用例是不是真能拦住回退，别只看绿）：

```bash
cp -a . /tmp/mut && cd /tmp/mut
export ASTRBOT_ROOT=/tmp/mut_root
# 例：把版本下限改回 4.13.0，应该红
sed -i 's/>=4.26.0/>=4.13.0/' metadata.yaml
/home/fsptd/文档/ChatGPT/.venv/bin/python -m pytest tests -q   # 应 2 failed
```

已验证过的关键变异：

| 回退什么 | 应红 |
|---|---|
| `resolve_overlay_dir` 回退到插件内目录 | 2 failed |
| `load()` 回落只判 `exists()` | 6 failed |
| 忽略迁移标记 | 3 failed |
| `_overlay_is_usable` 只判 `isinstance` | 6 failed |
| 版本下限改回 4.13.0 | 2 failed |
| README 恢复「导出备份」 | 1 failed |
| `verify_package.sh` 权限断言退回枚举 600/700 | 2 failed |
| 结论词元改回取第一个 | 5 failed |

---

## 六、生产机操作手册

```bash
# 打部署包：**只许走 release.sh**，不要手写 cp 清单。
cd /home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what
PYTHON=/home/fsptd/文档/ChatGPT/.venv/bin/python \
  OUT=/tmp/astrbot_plugin_eat_what-$(grep '^version:' metadata.yaml | awk '{print $2}').tgz \
  bash tools/release.sh
```

> 这一节以前是一段手写 `cp -a ... data ...`。它**会把 `data/cmd_config.json`
> （含 dashboard 密码哈希与 api_key）、`data/t2i_templates/`、`data/temp/`
> 一起打进部署包**——实测照抄那段命令，产物里 `cmd_config.json` 命中 1 个、
> t2i 4 个、temp 2 个，`tools/verify_package.sh` 判红。`release.sh` 用的是
> `REQUIRED_PATHS` 白名单（只取 `data/dishes.json` 与 `data/gallery.json` 两个
> 精确路径），并在 5.5/6 段解包复检禁止项。手写清单与白名单一旦不同源就会漂，
> 所以只留一个入口。

用 `ssh_upload` 上传（**bash 里的 `ssh txyun` 解析不了**，别名只在 `ssh_*` 工具里可见）：

```
ssh_upload(alias="txyun", localPath="/tmp/eatwhat-deploy.tgz", remotePath="/tmp/eatwhat-deploy.tgz")
```

```bash
# 备份 + 解包 + 重启
sudo -n mkdir -p /root/AstrBot/.rollback
sudo -n tar czf /root/AstrBot/.rollback/eatwhat-$(date +%Y%m%d_%H%M%S).tgz \
     -C /root/AstrBot/data/plugins astrbot_plugin_eat_what
sudo -n tar xzf /tmp/eatwhat-deploy.tgz -C /root/AstrBot/data/plugins/
sudo -n systemctl restart astrbot && sleep 12
systemctl is-active astrbot
sudo -n journalctl -u astrbot --since '1 min ago' --no-pager | grep -E 'eat_what|已就绪'
```

**部署成功的判据不是 `is-active`，是日志里这一行**：

```
吃点什么已就绪：菜品 96 道（breakfast 28、lunch 31、dinner 23、latenight 14），图库 88/88 可用
```

---

## 七、架构速查

```
main.py                  入口，__version__、EatWhat(Star)、单 handler（platform_adapter_type + event_message_type + regex）
src/commands.py          指令解析、时段判定、渲染、CommandRouter；RECENT_WINDOW_MIN=1 / MAX=20
src/platform_compat.py   通道判定、图文链构造、_readable_image 三重校验、日志截断 truncate_for_log、deliver
src/dishbook.py          菜品数据、overlay 迁移与原子写、隐藏/移除
src/gallery.py           图库索引、image_path（唯一合法取图入口）、坏键隔离
src/picker.py            选菜策略（轮转、冷却）
src/web_routes.py        8 条路由定义
src/web_api.py           路由实现、thumb 缩略图（base64 data URI，240px / q70 / 64 条缓存）
pages/manage/            管理页 index.html + app.js + style.css
data/dishes.json         96 道菜
data/gallery.json        88 条图库索引
assets/foods/*.jpg       88 张图
```

**两个框架坑，改代码前必读**：

1. 页面不能引用 `../../assets/*`——宿主 `plugin_page_service.py` 有 `relative_to(page_root)` 校验，会拒绝。取图必须走后端 `thumb` 端点返回 base64。
2. `Image.fromFileSystem()` 不校验文件存在（只 `resolve(strict=False)`），所以发送前必须自己 `is_file() + os.access(R_OK)`。

---

## 八、上一任踩过的坑（别重演）

1. **不设 `ASTRBOT_ROOT` 就跑测试** → `cmd_config.json`（真实密钥）写进插件目录，差点打包发出去。现已 `.gitignore` + 白名单双保险，但别试。
2. **只跑测试不做变异** → 修完不知道用例是不是真能拦住回退。第二轮审计就是靠变异发现「S3 回退后 379 全绿」= 零覆盖。
3. **信「子代理说修好了」** → 有一轮 agent 擅自把 CHANGELOG 审计行改成「可发布」，而复审结论是「需先修」。审计结论只有复审者能下。
4. **按标签断言** → 有次 workflow 脚本里 `${...}` 被当成模板表达式导致 `SyntaxError`，改用字符串拼接。
5. **`ssh` 别名** → 只在 `ssh_*` 工具里可见，bash 的 `ssh txyun` 报 `Could not resolve hostname`。

---

## 九、下一步建议（按优先级）

1. 修生产机版本不一致（第三节第 1 条）——这是唯一还在线上的问题。
2. 决定 `v0.1.1` tag 怎么办，然后发 GitHub Release。
3. 补 `pages/manage/index.html` 的版本号，让它从后端读，别再硬编码。
4. 统一 `_conf_schema.json` 的「吃货菜单 / 吃什么菜单」文案。
5. 想扩图库的话，`tools/fetch_images.py` 有抓取逻辑（Wikimedia Commons，UA + 1.2s 间隔 + 429 退避），当前冻结在 88 张。
