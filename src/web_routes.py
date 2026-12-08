"""本插件的 WebUI 后台接口约定（页面与后端的唯一契约）。"""

ROUTES = (
    # 只读
    ("summary", "GET", "_summary"),
    ("dishes", "GET", "_dishes"),
    ("settings", "GET", "_settings_get"),
    # 写
    ("settings", "POST", "_settings_set"),
    ("dishes/add", "POST", "_dishes_add"),
    ("dishes/remove", "POST", "_dishes_remove"),
    ("roll", "POST", "_roll"),
    ("thumb", "GET", "_thumb"),
)

# 接口路径前缀由 AstrBot 按插件名拼装：
# /api/v1/plugins/extensions/<插件目录名>/<endpoint>
PAGE_ENTRY = "pages/manage/index.html"
