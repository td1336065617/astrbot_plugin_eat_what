/* 吃点什么 · WebUI 管理页
 *
 * 契约（不可改，后端见 src/web_routes.py）：
 *   GET  summary          -> {version, total, visible, by_meal:{breakfast,lunch,dinner,latenight}, gallery:{total,available,missing:[]}}
 *   GET  dishes?meal=&page=&size= -> {items:[{id,name,meals,image,hidden,source,has_image}],total,page,size}
 *   GET  settings         -> 配置字典
 *   POST settings         -> 生效后的配置
 *   POST dishes/add       -> 新条目
 *   POST dishes/remove    -> 成功
 *   POST roll             -> 一次随机结果
 *   GET  thumb?f=<filename> -> {data_url,width,height}
 *
 * 桥接事实（源码核对过，不要再改）：
 *   - window.AstrBotPluginPage.apiGet/apiPost 的返回**已经是后端包里的 data**
 *     （宿主 PluginPagePage 的 handler: `(r.data?.data) ?? r.data`），所以这里
 *     绝不能再取一层 `.data`——本项目有过「多读一层永远显示 0」的真实事故。
 *   - endpoint 只能是相对名（宿主会拒绝含 / .. ? # 之外的空段……准确地说：
 *     含 ://、?、#、'\' 或空段/./.. 时直接抛错），宿主拼成
 *     /api/v1/plugins/extensions/<插件名>/<endpoint>。
 *   - 页面被 sandbox="allow-scripts allow-forms allow-downloads" 限制：
 *     没有 localStorage / sessionStorage、不能弹 alert/confirm，
 *     状态只放内存（这个模块的 state 对象）。
 *   - 缩略图一律走 thumb 接口（宿主把页面资源强制限制在 pages/manage/ 内，
 *     ../../assets/foods/xxx.jpg 会被 404），thumb 返回 data URI 直接给 img.src。
 */
(function () {
  "use strict";

  // ------------------------------------------------------------------ 常量

  var MEALS = ["breakfast", "lunch", "dinner", "latenight"];
  var MEAL_LABELS = {
    breakfast: "早餐",
    lunch: "午餐",
    dinner: "晚餐",
    latenight: "夜宵"
  };
  var PAGE_SIZE = 12;
  var VIEW_TITLES = {
    overview: "概览",
    dishes: "菜品与图库",
    add: "添加菜品",
    settings: "设置"
  };
  var DEFAULTS = {
    enable_images: true,
    cooldown_seconds: 3,
    avoid_repeat: true,
    recent_window: 5,
    default_meal: "smart",
    show_blurb: true,
    menu_command: true
  };

  // ------------------------------------------------------------------ 状态（沙箱里没有 storage，只放内存）

  var state = {
    view: "overview",
    summary: null,
    page: 1,
    meal: "",
    dishes: [],
    dishTotal: 0,
    dishPage: 1,
    settings: null,
    pendingModalOk: null,
    thumbCache: Object.create(null),
    thumbQueue: [],
    thumbActive: 0,
    booted: false
  };

  var bootBar = null;
  var bootText = null;
  var bootError = null;
  var bootErrorText = null;
  var bootRetry = null;
  var toasts = null;
  var nav = null;
  var scrim = null;
  var navToggle = null;
  var viewTitle = null;
  var ovStats = null;
  var ovGallery = null;
  var navVersion = null;
  var rollMeal = null;
  var btnRoll = null;
  var rollResult = null;
  var filterMeal = null;
  var dishStatus = null;
  var dishBody = null;
  var dishPrev = null;
  var dishNext = null;
  var dishPagerInfo = null;
  var addName = null;
  var addMealBreakfast = null;
  var addMealLunch = null;
  var addMealDinner = null;
  var addMealLatenight = null;
  var addStatus = null;
  var btnAddDish = null;
  var setEnableImages = null;
  var setCooldown = null;
  var setAvoidRepeat = null;
  var setRecentWindow = null;
  var setDefaultMeal = null;
  var setShowBlurb = null;
  var setMenuCommand = null;
  var settingsStatus = null;
  var btnSaveSettings = null;
  var btnReloadSettings = null;
  var modal = null;
  var modalTitle = null;
  var modalText = null;
  var modalOk = null;
  var modalCancel = null;

  // ------------------------------------------------------------------ 小工具

  function byId(id) {
    return document.getElementById(id);
  }

  function isObject(value) {
    return value !== null && typeof value === "object";
  }

  function toArray(value) {
    return Array.isArray(value) ? value : [];
  }

  function toCount(value) {
    var n = typeof value === "number" ? value : parseInt(value, 10);
    if (!isFinite(n) || n < 0) {
      return 0;
    }
    return Math.floor(n);
  }

  /** 从任意形状的失败里提取一条可读的中文原因，绝不返回空串。 */
  function reasonOf(error, fallback) {
    if (typeof error === "string" && error.trim()) {
      return error.trim();
    }
    if (isObject(error)) {
      if (typeof error.message === "string" && error.message.trim()) {
        return error.message.trim();
      }
      if (typeof error.reason === "string" && error.reason.trim()) {
        return error.reason.trim();
      }
      if (isObject(error.response) && typeof error.response.data === "object") {
        var body = error.response.data;
        if (isObject(body)) {
          if (typeof body.message === "string" && body.message.trim()) {
            return body.message.trim();
          }
          if (typeof body.error === "string" && body.error.trim()) {
            return body.error.trim();
          }
        }
      }
    }
    return fallback || "操作失败，脚本没有拿到具体原因";
  }

  /** 桥接可能直接抛，也可能 resolve 出 {status:"error"}；统一在这里收口。 */
  function unwrap(payload) {
    if (isObject(payload)) {
      if (payload.status === "error") {
        throw new Error(reasonOf(payload.message || payload.error, "后端返回错误"));
      }
      if (Object.prototype.hasOwnProperty.call(payload, "data") &&
          !Object.prototype.hasOwnProperty.call(payload, "total") &&
          !Object.prototype.hasOwnProperty.call(payload, "items")) {
        // 极端兜底：万一宿主没剥壳，这里再剥一层。
        return payload.data;
      }
    }
    return payload;
  }

  function api() {
    var bridge = window.AstrBotPluginPage;
    if (!bridge || typeof bridge.apiGet !== "function" || typeof bridge.apiPost !== "function") {
      throw new Error("页面桥接脚本没有加载（window.AstrBotPluginPage 不可用）");
    }
    return bridge;
  }

  function apiGet(endpoint, params) {
    return Promise.resolve(api().apiGet(endpoint, params || {})).then(unwrap);
  }

  function apiPost(endpoint, body) {
    return Promise.resolve(api().apiPost(endpoint, body || {})).then(unwrap);
  }

  // ------------------------------------------------------------------ toast

  function toast(message, kind) {
    if (!toasts) {
      return;
    }
    var el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = String(message == null ? "" : message);
    toasts.appendChild(el);
    window.setTimeout(function () {
      if (el.parentNode) {
        el.parentNode.removeChild(el);
      }
    }, kind === "err" ? 6000 : 3600);
  }

  // ------------------------------------------------------------------ 加载 / 失败态

  function showLoading(text) {
    if (bootBar) {
      bootBar.hidden = false;
    }
    if (bootText) {
      bootText.textContent = text || "正在加载…";
    }
    if (bootError) {
      bootError.hidden = true;
    }
  }

  function showLoaded() {
    if (bootBar) {
      bootBar.hidden = true;
    }
    if (bootError) {
      bootError.hidden = true;
    }
    state.booted = true;
  }

  function showError(error, fallback) {
    if (bootBar) {
      bootBar.hidden = true;
    }
    if (bootError) {
      bootError.hidden = false;
    }
    if (bootErrorText) {
      bootErrorText.textContent = reasonOf(error, fallback || "加载失败");
    }
  }

  // ------------------------------------------------------------------ 视图切换

  function setView(name) {
    var next = Object.prototype.hasOwnProperty.call(VIEW_TITLES, name) ? name : "overview";
    state.view = next;
    var sections = document.querySelectorAll(".view");
    for (var i = 0; i < sections.length; i += 1) {
      sections[i].hidden = sections[i].getAttribute("data-view") !== next;
    }
    var items = document.querySelectorAll(".nav-item");
    for (var j = 0; j < items.length; j += 1) {
      var target = items[j].getAttribute("data-nav");
      if (target === next) {
        items[j].classList.add("active");
      } else {
        items[j].classList.remove("active");
      }
    }
    if (viewTitle) {
      viewTitle.textContent = VIEW_TITLES[next];
    }
    document.body.classList.remove("nav-open");
    if (scrim) {
      scrim.hidden = true;
    }
    if (next === "settings" && !state.settings) {
      loadSettings();
    }
    if (next === "dishes") {
      loadDishes();
    }
  }

  function toggleNav() {
    var open = !document.body.classList.contains("nav-open");
    document.body.classList.toggle("nav-open", open);
    if (scrim) {
      scrim.hidden = !open;
    }
  }

  // ------------------------------------------------------------------ 概览

  function renderSummary(summary) {
    var data = isObject(summary) ? summary : {};
    var byMeal = isObject(data.by_meal) ? data.by_meal : {};
    var gallery = isObject(data.gallery) ? data.gallery : {};
    var total = toCount(data.total);
    var visible = toCount(data.visible);
    var available = toCount(gallery.available);
    var galleryTotal = toCount(gallery.total);
    var missing = toArray(gallery.missing);

    var cells = [
      { num: total, lbl: "菜品总数" },
      { num: visible, lbl: "可见菜品" },
      { num: available + " / " + galleryTotal, lbl: "图库可用" }
    ];
    for (var i = 0; i < MEALS.length; i += 1) {
      cells.push({ num: toCount(byMeal[MEALS[i]]), lbl: MEAL_LABELS[MEALS[i]] });
    }

    if (ovStats) {
      ovStats.textContent = "";
      for (var k = 0; k < cells.length; k += 1) {
        var box = document.createElement("div");
        box.className = "stat";
        var num = document.createElement("div");
        num.className = "num";
        num.textContent = String(cells[k].num);
        var lbl = document.createElement("div");
        lbl.className = "lbl";
        lbl.textContent = cells[k].lbl;
        box.appendChild(num);
        box.appendChild(lbl);
        ovStats.appendChild(box);
      }
    }

    if (ovGallery) {
      if (missing.length) {
        var shown = missing.slice(0, 8).join("、");
        var more = missing.length > 8 ? " 等 " + missing.length + " 个" : "";
        ovGallery.textContent = "缺失图片：" + shown + more;
      } else {
        ovGallery.textContent = "图库图片齐全，所有菜品都有实拍图。";
      }
    }

    // 版本号来自后端 summary.version；取不到就保持空（不显示「v」这样的半截标记）。
    if (navVersion) {
      var version = typeof data.version === "string" ? data.version.trim() : "";
      navVersion.textContent = version ? "v" + version : "";
    }
  }

  function loadSummary() {
    return apiGet("summary").then(function (data) {
      state.summary = isObject(data) ? data : {};
      renderSummary(state.summary);
      return state.summary;
    });
  }

  function doRoll() {
    var meal = rollMeal ? rollMeal.value : "";
    var body = {};
    if (meal) {
      body.meal = meal;
    }
    if (btnRoll) {
      btnRoll.disabled = true;
    }
    if (rollResult) {
      rollResult.textContent = "正在抽…";
    }
    return apiPost("roll", body)
      .then(function (data) {
        var payload = isObject(data) ? data : {};
        var name = typeof payload.name === "string" ? payload.name : "";
        var pickedMeal = typeof payload.meal === "string" ? payload.meal : meal;
        if (!name) {
          throw new Error("后端没有返回菜名");
        }
        if (rollResult) {
          rollResult.textContent = "";
          var strong = document.createElement("b");
          strong.textContent = name;
          rollResult.appendChild(strong);
          var label = MEAL_LABELS[pickedMeal] || pickedMeal || "全时段";
          var span = document.createElement("span");
          span.className = "hint";
          span.textContent = "　（" + label + "）";
          rollResult.appendChild(span);
        }
        toast("抽到：" + name, "ok");
      })
      .catch(function (error) {
        if (rollResult) {
          rollResult.textContent = "试抽失败：" + reasonOf(error, "未知原因");
        }
        toast("试抽失败：" + reasonOf(error, "未知原因"), "err");
      })
      .then(function () {
        if (btnRoll) {
          btnRoll.disabled = false;
        }
      });
  }

  // ------------------------------------------------------------------ 缩略图（走 thumb 接口拿 data URI）

  function placeholder(text) {
    var box = document.createElement("div");
    box.className = "thumb-fallback";
    box.textContent = text || "无图";
    return box;
  }

  // 注意：契约里的 `GET thumb?f=<filename>` 是 HTTP 形状；走桥接时 endpoint 不能带
  // `?`（宿主会以 "Plugin bridge endpoint is invalid." 直接拒绝），必须写成
  // apiGet("thumb", {f: filename})，由宿主拼 query。
  var THUMB_CONCURRENCY = 4;
  var THUMB_CACHE_LIMIT = 300;

  function cacheThumb(filename, dataUrl) {
    var keys = Object.keys(state.thumbCache);
    if (keys.length >= THUMB_CACHE_LIMIT) {
      // 沙箱里没有 storage，纯内存缓存；超过上限整体丢弃，避免无限增长。
      state.thumbCache = Object.create(null);
    }
    state.thumbCache[filename] = dataUrl;
  }

  function pumpThumbs() {
    while (state.thumbActive < THUMB_CONCURRENCY && state.thumbQueue.length) {
      var job = state.thumbQueue.shift();
      state.thumbActive += 1;
      runThumbJob(job);
    }
  }

  function runThumbJob(job) {
    apiGet("thumb", { f: job.filename })
      .then(function (data) {
        var payload = isObject(data) ? data : {};
        var dataUrl = typeof payload.data_url === "string" ? payload.data_url : "";
        if (!dataUrl || dataUrl.indexOf("data:") !== 0) {
          throw new Error("后端没有返回 data URI");
        }
        cacheThumb(job.filename, dataUrl);
        var img = makeThumbImage(dataUrl, job.alt);
        if (job.mounted()) {
          if (job.box.parentNode === job.cell) {
            job.cell.replaceChild(img, job.box);
          } else {
            job.cell.appendChild(img);
          }
        }
      })
      .catch(function (error) {
        if (!job.mounted()) {
          return;
        }
        var fallback = placeholder(job.filename);
        fallback.title = "缩略图加载失败：" + reasonOf(error, "未知原因");
        if (job.box.parentNode === job.cell) {
          job.cell.replaceChild(fallback, job.box);
        }
      })
      .then(function () {
        state.thumbActive -= 1;
        pumpThumbs();
      });
  }

  /** 把缩略图塞进单元格；失败就降级成文件名标记，不留空白也不留坏图。 */
  function mountThumb(cell, dish) {
    var filename = typeof dish.image === "string" ? dish.image : "";
    if (!dish.has_image || !filename) {
      cell.appendChild(placeholder("无图"));
      return;
    }
    var cached = state.thumbCache[filename];
    if (cached) {
      cell.appendChild(makeThumbImage(cached, dish.name));
      return;
    }
    var loadingBox = placeholder("加载中");
    cell.appendChild(loadingBox);
    var job = {
      cell: cell,
      box: loadingBox,
      filename: filename,
      alt: dish.name,
      mounted: function () {
        // 列表可能已经重渲染，单元格脱离文档时不要再动 DOM。
        return loadingBox.parentNode === cell && cell.isConnected !== false;
      }
    };
    state.thumbQueue.push(job);
    pumpThumbs();
  }

  function makeThumbImage(src, alt) {
    var img = document.createElement("img");
    img.className = "thumb";
    img.alt = alt ? alt + " 缩略图" : "缩略图";
    img.loading = "lazy";
    img.src = src;
    img.addEventListener("error", function () {
      var fallback = placeholder("图坏了");
      if (img.parentNode) {
        img.parentNode.replaceChild(fallback, img);
      }
    });
    return img;
  }

  // ------------------------------------------------------------------ 菜品列表

  function mealBadges(meals) {
    var list = toArray(meals);
    var frag = document.createDocumentFragment();
    if (!list.length) {
      var none = document.createElement("span");
      none.className = "badge plain";
      none.textContent = "未设时段";
      frag.appendChild(none);
      return frag;
    }
    for (var i = 0; i < list.length; i += 1) {
      var badge = document.createElement("span");
      badge.className = "badge info";
      badge.textContent = MEAL_LABELS[list[i]] || String(list[i]);
      frag.appendChild(badge);
    }
    return frag;
  }

  function renderDishes() {
    if (!dishBody) {
      return;
    }
    dishBody.textContent = "";
    if (!state.dishes.length) {
      var emptyRow = document.createElement("tr");
      var emptyCell = document.createElement("td");
      emptyCell.colSpan = 6;
      emptyCell.className = "muted";
      emptyCell.textContent = "当前筛选条件下没有菜品。";
      emptyRow.appendChild(emptyCell);
      dishBody.appendChild(emptyRow);
      return;
    }

    for (var i = 0; i < state.dishes.length; i += 1) {
      var dish = state.dishes[i] || {};
      var row = document.createElement("tr");

      var thumbCell = document.createElement("td");
      thumbCell.className = "col-thumb";
      mountThumb(thumbCell, dish);
      row.appendChild(thumbCell);

      var nameCell = document.createElement("td");
      nameCell.className = "name col-name";
      nameCell.textContent = typeof dish.name === "string" ? dish.name : "(未命名)";
      row.appendChild(nameCell);

      var mealCell = document.createElement("td");
      mealCell.className = "col-meal";
      mealCell.appendChild(mealBadges(dish.meals));
      row.appendChild(mealCell);

      var sourceCell = document.createElement("td");
      sourceCell.className = "col-source";
      var sourceBadge = document.createElement("span");
      var isUser = dish.source === "user";
      sourceBadge.className = "badge " + (isUser ? "ok" : "plain");
      sourceBadge.textContent = isUser ? "用户添加" : "内置";
      sourceCell.appendChild(sourceBadge);
      row.appendChild(sourceCell);

      var statusCell = document.createElement("td");
      statusCell.className = "col-status";
      var statusBadge = document.createElement("span");
      statusBadge.className = "badge " + (dish.hidden ? "warn" : "ok");
      statusBadge.textContent = dish.hidden ? "已隐藏" : "显示中";
      statusCell.appendChild(statusBadge);
      row.appendChild(statusCell);

      var actionCell = document.createElement("td");
      actionCell.className = "col-action";
      var button = document.createElement("button");
      button.className = "btn small " + (dish.hidden ? "secondary" : "danger");
      button.type = "button";
      // 按钮词必须和后端真实语义对齐（见 toggleDish）：内置项是「隐藏」，
      // 用户项是「移除」，两者落点不同，不能共用一个「隐藏」标签。
      button.textContent = dish.hidden ? "恢复" : (isUser ? "移除" : "隐藏");
      button.addEventListener("click", (function (target) {
        return function () {
          toggleDish(target);
        };
      })(dish));
      actionCell.appendChild(button);
      row.appendChild(actionCell);

      dishBody.appendChild(row);
    }
  }

  function renderPager() {
    var total = toCount(state.dishTotal);
    var page = toCount(state.dishPage) || 1;
    var pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    if (dishPagerInfo) {
      dishPagerInfo.textContent = "第 " + page + " / " + pages + " 页，共 " + total + " 道";
    }
    if (dishPrev) {
      dishPrev.disabled = page <= 1;
    }
    if (dishNext) {
      dishNext.disabled = page >= pages;
    }
  }

  function loadDishes() {
    var params = { page: state.page, size: PAGE_SIZE };
    if (state.meal) {
      params.meal = state.meal;
    }
    if (dishStatus) {
      dishStatus.textContent = "加载中…";
    }
    return apiGet("dishes", params)
      .then(function (data) {
        var payload = isObject(data) ? data : {};
        state.dishes = toArray(payload.items);
        state.dishTotal = toCount(payload.total);
        state.dishPage = toCount(payload.page) || state.page;
        renderDishes();
        renderPager();
        if (dishStatus) {
          dishStatus.textContent = "共 " + state.dishTotal + " 道菜";
        }
      })
      .catch(function (error) {
        state.dishes = [];
        state.dishTotal = 0;
        renderDishes();
        renderPager();
        var reason = reasonOf(error, "未知原因");
        if (dishStatus) {
          dishStatus.textContent = "加载失败：" + reason;
        }
        toast("菜品加载失败：" + reason, "err");
      });
  }

  // ------------------------------------------------------------------ 隐藏 / 恢复

  function openModal(title, text, onOk) {
    if (!modal) {
      return;
    }
    if (modalTitle) {
      modalTitle.textContent = title;
    }
    if (modalText) {
      modalText.textContent = text;
    }
    modal.hidden = false;
    state.pendingModalOk = typeof onOk === "function" ? onOk : null;
  }

  function closeModal() {
    if (modal) {
      modal.hidden = true;
    }
    state.pendingModalOk = null;
    if (modalOk) {
      modalOk.disabled = false;
    }
  }

  function toggleDish(dish) {
    var id = typeof dish.id === "string" ? dish.id : "";
    if (!id) {
      toast("这条菜品没有 id，无法操作", "err");
      return;
    }
    var isUser = dish.source === "user";
    var hiding = !dish.hidden;
    // 「隐藏」按钮在两种来源上落点不同（后端 _dishes_remove 的语义）：
    //   内置菜品 → 只写 hidden 标记，条目留在列表里、随时可点「恢复」；
    //   用户菜品 → 物理删除，直接从这个列表消失，不能恢复。
    // 所以按钮词、弹窗标题、弹窗正文必须按来源分开，文案不能跟着按钮名走。
    var action = isUser ? "移除" : "隐藏";
    var name = typeof dish.name === "string" ? dish.name : id;

    if (!hiding) {
      // 恢复：用户添加的与内置的走同一条「重新加回来」路径，不需要确认。
      callRemove(id, "恢复", name);
      return;
    }

    // 路径只写到「插件数据目录 / plugin_data / 插件名」这一级，不写死任何
    // 绝对路径或主机路径：框架数据目录由 AstrBot 的 StarTools.get_data_dir(插件名)
    // 决定，机器不同落点就不同（见 src/dishbook.py 的 resolve_overlay_dir）。
    var detail = isUser
      ? "「" + name + "」是你自己添加的菜品：这一步会把它从列表里移除（不是隐藏，移除后不能恢复）；" +
        "记录会同时从插件数据目录下 plugin_data/astrbot_plugin_eat_what/ 的 dishes_overlay.json 里删掉。"
      : "「" + name + "」是内置菜品：内置菜品只能隐藏、不能删除，列表里会标成「已隐藏」，随时可以点「恢复」加回来。";
    openModal("确认" + action + "菜品", detail, function () {
      callRemove(id, action, name);
    });
  }

  function callRemove(id, verb, name) {
    return apiPost("dishes/remove", { id: id })
      .then(function () {
        toast(verb + "成功：" + name, "ok");
        return Promise.all([loadSummary(), loadDishes()]);
      })
      .catch(function (error) {
        toast(verb + "失败：" + reasonOf(error, "未知原因"), "err");
      });
  }

  // ------------------------------------------------------------------ 添加菜品

  function selectedMeals() {
    var pairs = [
      [addMealBreakfast, "breakfast"],
      [addMealLunch, "lunch"],
      [addMealDinner, "dinner"],
      [addMealLatenight, "latenight"]
    ];
    var picked = [];
    for (var i = 0; i < pairs.length; i += 1) {
      if (pairs[i][0] && pairs[i][0].checked) {
        picked.push(pairs[i][1]);
      }
    }
    return picked;
  }

  function submitDish() {
    var name = addName ? String(addName.value || "").replace(/^\s+|\s+$/g, "") : "";
    var meals = selectedMeals();
    if (!name) {
      toast("菜名不能为空", "err");
      return;
    }
    if (name.length > 24) {
      toast("菜名最多 24 字", "err");
      return;
    }
    if (!meals.length) {
      toast("至少勾选一个时段", "err");
      return;
    }
    if (btnAddDish) {
      btnAddDish.disabled = true;
    }
    if (addStatus) {
      addStatus.textContent = "正在保存…";
    }
    apiPost("dishes/add", { name: name, meals: meals })
      .then(function (data) {
        var created = isObject(data) ? data : {};
        var label = typeof created.name === "string" ? created.name : name;
        toast("已添加：" + label, "ok");
        if (addStatus) {
          addStatus.textContent = "已添加「" + label + "」。菜名最长 24 字，不能与已有菜品重名。";
        }
        if (addName) {
          addName.value = "";
        }
        var boxes = [addMealBreakfast, addMealLunch, addMealDinner, addMealLatenight];
        for (var i = 0; i < boxes.length; i += 1) {
          if (boxes[i]) {
            boxes[i].checked = false;
          }
        }
        state.page = 1;
        return Promise.all([loadSummary(), loadDishes()]);
      })
      .catch(function (error) {
        var reason = reasonOf(error, "未知原因");
        toast("添加失败：" + reason, "err");
        if (addStatus) {
          addStatus.textContent = "添加失败：" + reason;
        }
      })
      .then(function () {
        if (btnAddDish) {
          btnAddDish.disabled = false;
        }
      });
  }

  // ------------------------------------------------------------------ 设置

  /** 读元素上的一个数值属性；缺失或不是数字返回 null（不自己编默认值）。 */
  function numericAttr(el, name) {
    if (!el || typeof el.getAttribute !== "function") {
      return null;
    }
    var raw = el.getAttribute(name);
    if (raw === null || raw === "") {
      return null;
    }
    var n = parseInt(String(raw), 10);
    return isFinite(n) ? n : null;
  }

  // recent_window / cooldown_seconds 这类数字控件的合法区间只有一处真源：
  // index.html 里该 <input> 自己的 min/max 属性（后端 src/commands.py 的
  // RECENT_WINDOW_MIN / RECENT_WINDOW_MAX 由 tests 与它锁死）。页面这里只按控件
  // 自己的属性收口，绝不再写一份数字——否则改后端常量时页面会静默显示另一个值。
  // 属性缺失（例如宿主改写了 HTML）就不收口：宁可如实显示，也不猜一个范围。
  function clampToOwnRange(el, value) {
    var min = numericAttr(el, "min");
    var max = numericAttr(el, "max");
    var out = value;
    if (min !== null && out < min) {
      out = min;
    }
    if (max !== null && out > max) {
      out = max;
    }
    return out;
  }

  function settingValue(key, fallback) {
    var src = state.settings;
    if (isObject(src) && Object.prototype.hasOwnProperty.call(src, key)) {
      return src[key];
    }
    return fallback;
  }

  function renderSettings() {
    var boolKeys = [
      ["setEnableImages", "enable_images"],
      ["setAvoidRepeat", "avoid_repeat"],
      ["setShowBlurb", "show_blurb"],
      ["setMenuCommand", "menu_command"]
    ];
    var boxes = {
      setEnableImages: setEnableImages,
      setAvoidRepeat: setAvoidRepeat,
      setShowBlurb: setShowBlurb,
      setMenuCommand: setMenuCommand
    };
    for (var i = 0; i < boolKeys.length; i += 1) {
      var el = boxes[boolKeys[i][0]];
      var key = boolKeys[i][1];
      if (el) {
        el.checked = Boolean(settingValue(key, DEFAULTS[key]));
      }
    }
    if (setCooldown) {
      setCooldown.value = String(toCount(settingValue("cooldown_seconds", DEFAULTS.cooldown_seconds)));
    }
    if (setRecentWindow) {
      var rawWindow = toCount(settingValue("recent_window", DEFAULTS.recent_window));
      setRecentWindow.value = String(clampToOwnRange(setRecentWindow, rawWindow));
    }
    if (setDefaultMeal) {
      var rawMeal = settingValue("default_meal", DEFAULTS.default_meal);
      setDefaultMeal.value = typeof rawMeal === "string" ? rawMeal : DEFAULTS.default_meal;
    }
  }

  function loadSettings() {
    if (settingsStatus) {
      settingsStatus.textContent = "正在读取配置…";
    }
    return apiGet("settings")
      .then(function (data) {
        state.settings = isObject(data) ? data : {};
        renderSettings();
        if (settingsStatus) {
          settingsStatus.textContent = "已读取当前生效的配置。";
        }
        return state.settings;
      })
      .catch(function (error) {
        var reason = reasonOf(error, "未知原因");
        if (settingsStatus) {
          settingsStatus.textContent = "读取配置失败：" + reason;
        }
        toast("读取配置失败：" + reason, "err");
        throw error;
      });
  }

  function collectSettings() {
    var body = {};
    if (setEnableImages) {
      body.enable_images = Boolean(setEnableImages.checked);
    }
    if (setCooldown) {
      body.cooldown_seconds = toCount(setCooldown.value);
    }
    if (setAvoidRepeat) {
      body.avoid_repeat = Boolean(setAvoidRepeat.checked);
    }
    if (setRecentWindow) {
      body.recent_window = toCount(setRecentWindow.value);
    }
    if (setDefaultMeal) {
      body.default_meal = setDefaultMeal.value;
    }
    if (setShowBlurb) {
      body.show_blurb = Boolean(setShowBlurb.checked);
    }
    if (setMenuCommand) {
      body.menu_command = Boolean(setMenuCommand.checked);
    }
    return body;
  }

  function sameValue(a, b) {
    if (typeof a === "boolean" || typeof b === "boolean") {
      return Boolean(a) === Boolean(b);
    }
    if (typeof a === "number" || typeof b === "number") {
      return Number(a) === Number(b);
    }
    return String(a == null ? "" : a) === String(b == null ? "" : b);
  }

  function saveSettings() {
    var body = collectSettings();
    if (btnSaveSettings) {
      btnSaveSettings.disabled = true;
    }
    if (settingsStatus) {
      settingsStatus.textContent = "正在保存…";
    }
    return apiPost("settings", body)
      .then(function (data) {
        state.settings = isObject(data) ? data : {};
        // 保存后立刻回读一次，跟后端真实生效值比对。
        return apiGet("settings").then(function (fresh) {
          state.settings = isObject(fresh) ? fresh : state.settings;
          renderSettings();
          var drift = [];
          for (var key in body) {
            if (Object.prototype.hasOwnProperty.call(body, key) &&
                !sameValue(body[key], state.settings[key])) {
              drift.push(key);
            }
          }
          if (drift.length) {
            var message = "保存后回读不一致：" + drift.join("、");
            if (settingsStatus) {
              settingsStatus.textContent = message;
            }
            toast(message, "err");
          } else {
            if (settingsStatus) {
              settingsStatus.textContent = "已保存并校验，配置生效。";
            }
            toast("设置已保存", "ok");
          }
          return state.settings;
        });
      })
      .catch(function (error) {
        var reason = reasonOf(error, "未知原因");
        if (settingsStatus) {
          settingsStatus.textContent = "保存失败：" + reason;
        }
        toast("保存失败：" + reason, "err");
      })
      .then(function () {
        if (btnSaveSettings) {
          btnSaveSettings.disabled = false;
        }
      });
  }

  // ------------------------------------------------------------------ 绑定

  function bind() {
    bootBar = byId("bootBar");
    bootText = byId("bootText");
    bootError = byId("bootError");
    bootErrorText = byId("bootErrorText");
    bootRetry = byId("btnBootRetry");
    toasts = byId("toasts");
    nav = byId("nav");
    scrim = byId("scrim");
    navToggle = byId("navToggle");
    viewTitle = byId("viewTitle");
    ovStats = byId("ovStats");
    ovGallery = byId("ovGallery");
    navVersion = byId("navVersion");
    rollMeal = byId("rollMeal");
    btnRoll = byId("btnRoll");
    rollResult = byId("rollResult");
    filterMeal = byId("filterMeal");
    dishStatus = byId("dishStatus");
    dishBody = byId("dishBody");
    dishPrev = byId("btnDishPrev");
    dishNext = byId("btnDishNext");
    dishPagerInfo = byId("dishPagerInfo");
    addName = byId("addName");
    addMealBreakfast = byId("addMealBreakfast");
    addMealLunch = byId("addMealLunch");
    addMealDinner = byId("addMealDinner");
    addMealLatenight = byId("addMealLatenight");
    addStatus = byId("addStatus");
    btnAddDish = byId("btnAddDish");
    setEnableImages = byId("setEnableImages");
    setCooldown = byId("setCooldown");
    setAvoidRepeat = byId("setAvoidRepeat");
    setRecentWindow = byId("setRecentWindow");
    setDefaultMeal = byId("setDefaultMeal");
    setShowBlurb = byId("setShowBlurb");
    setMenuCommand = byId("setMenuCommand");
    settingsStatus = byId("settingsStatus");
    btnSaveSettings = byId("btnSaveSettings");
    btnReloadSettings = byId("btnReloadSettings");
    modal = byId("modal");
    modalTitle = byId("modalTitle");
    modalText = byId("modalText");
    modalOk = byId("modalOk");
    modalCancel = byId("modalCancel");

    var reload = byId("btnReload");

    if (navToggle) {
      navToggle.addEventListener("click", toggleNav);
    }
    if (scrim) {
      scrim.addEventListener("click", toggleNav);
    }
    var items = document.querySelectorAll(".nav-item");
    for (var i = 0; i < items.length; i += 1) {
      items[i].addEventListener("click", function (event) {
        event.preventDefault();
        var target = this.getAttribute("data-nav") || "overview";
        setView(target);
        if (window.location && typeof window.location.hash === "string") {
          try {
            window.location.hash = target;
          } catch (error) {
            /* 沙箱里改 hash 可能被拒，视图已经切好，忽略。 */
          }
        }
        if (target === "overview") {
          loadSummary().catch(function (error) {
            toast("概览刷新失败：" + reasonOf(error, "未知原因"), "err");
          });
        }
      });
    }
    if (reload) {
      reload.addEventListener("click", refreshAll);
    }
    if (bootRetry) {
      bootRetry.addEventListener("click", bootstrap);
    }
    if (btnRoll) {
      btnRoll.addEventListener("click", doRoll);
    }
    if (filterMeal) {
      filterMeal.addEventListener("change", function () {
        state.meal = filterMeal.value || "";
        state.page = 1;
        loadDishes();
      });
    }
    if (dishPrev) {
      dishPrev.addEventListener("click", function () {
        if (state.page > 1) {
          state.page -= 1;
          loadDishes();
        }
      });
    }
    if (dishNext) {
      dishNext.addEventListener("click", function () {
        var pages = Math.max(1, Math.ceil(toCount(state.dishTotal) / PAGE_SIZE));
        if (state.page < pages) {
          state.page += 1;
          loadDishes();
        }
      });
    }
    if (btnAddDish) {
      btnAddDish.addEventListener("click", submitDish);
    }
    if (btnSaveSettings) {
      btnSaveSettings.addEventListener("click", saveSettings);
    }
    if (btnReloadSettings) {
      btnReloadSettings.addEventListener("click", function () {
        loadSettings().catch(function () {
          /* loadSettings 已经 toast + 改状态文案，这里只吞掉 promise 拒绝。 */
        });
      });
    }
    if (modalOk) {
      modalOk.addEventListener("click", function () {
        var handler = state.pendingModalOk;
        modalOk.disabled = true;
        closeModal();
        if (typeof handler === "function") {
          handler();
        }
      });
    }
    if (modalCancel) {
      modalCancel.addEventListener("click", closeModal);
    }
    if (modal) {
      modal.addEventListener("click", function (event) {
        if (event.target === modal) {
          closeModal();
        }
      });
    }
  }

  // ------------------------------------------------------------------ 启动

  function refreshAll() {
    showLoading("正在刷新菜品数据…");
    return Promise.all([loadSummary(), loadDishes()])
      .then(function () {
        showLoaded();
        toast("已刷新", "ok");
      })
      .catch(function (error) {
        showError(error, "刷新失败");
      });
  }

  function bootstrap() {
    showLoading("正在加载菜品数据…");
    return Promise.all([loadSummary(), loadDishes()])
      .then(function () {
        showLoaded();
      })
      .catch(function (error) {
        showError(error, "加载失败");
      });
  }

  function initialView() {
    var hash = "";
    try {
      hash = String(window.location.hash || "").replace(/^#\/?/, "");
    } catch (error) {
      hash = "";
    }
    if (Object.prototype.hasOwnProperty.call(VIEW_TITLES, hash)) {
      return hash;
    }
    return "overview";
  }

  function main() {
    bind();
    setView(initialView());
    var bridge = window.AstrBotPluginPage;
    if (bridge && typeof bridge.ready === "function") {
      // 宿主注入的 context 到了再拉数据；超时也不干等，反正 apiGet 自己会排队。
      var timer = window.setTimeout(bootstrap, 3000);
      Promise.resolve(bridge.ready())
        .then(function () {
          window.clearTimeout(timer);
          return bootstrap();
        })
        .catch(function () {
          window.clearTimeout(timer);
          bootstrap();
        });
    } else {
      bootstrap();
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", main);
  } else {
    main();
  }
})();
