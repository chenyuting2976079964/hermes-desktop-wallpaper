# Hermes Desktop Wallpaper（桌面壁纸插件）

Hermes 桌面应用（dashboard）的壁纸插件：让 Hermes 桌面 App 的背景变成你自己的图片，
并能一键写入 Windows 桌面壁纸。

> Hermes Agent is built by Nous Research. This is a user-side dashboard plugin,
> part of the dashboard plugin API (`/api/plugins/<name>/`).

## 它解决什么问题

Electron 的渲染进程**禁止加载本地 `file://` 图片**，所以桌面 App 想"把用户选的一张图
画成窗口背景"不能直接引用文件路径。本插件在 dashboard 的 Web 服务端起一个
FastAPI 后端，把图片读成 **base64 data-URI** 返回，前端拿到后直接 `background: url(data:…)`
——全程不碰 `file://`。

## 功能

- **图片库**：从壁纸文件夹（默认 `D:\hermes\backgrounds`，可配）列出/预览/导入图片
- **data-URI 服务**：整图（12 MB 上限）与 480 px 缩略图，带 MIME 推断
- **亮度感知**：对每张图算 16×16 灰度平均亮度（0..1，带 mtime+size 缓存），
  前端据此在深/浅两套 UI 配色里自动选可读的一组，任何壁纸上文字都不糊
- **并发安全的导入**：`O_EXCL` 原子创建 + `-1/-2` 去重，多窗口同时导入互不覆盖；
  导入前做 PIL 内容校验，假扩展名文件 415 拒收，坏图不会污染图片库
- **选择记忆**：`POST /selection` 记住你选的壁纸，App 重启可恢复（侧车文件
  `.wallpaper-selection.json`）
- **随机抽卡**：`GET /random`，配合"换一张"按钮
- **写入 Windows 桌面壁纸**：`POST /apply`（SystemParametersInfoW），
  `GET /current` 读注册表看你当前的桌面壁纸

## 安装

Hermes 的安装目录叫 **Hermes home**（放着 `config.yaml` 的那个目录）。
默认位置：

- Windows 标准安装：`C:\Users\<你>\.hermes`
- Linux / macOS：`~/.hermes`
- 自定义安装（如 D 盘）：环境变量 `HERMES_HOME` 指哪里就是哪里
  （本机进程里 `echo %HERMES_HOME%` / `echo $HERMES_HOME` 可查）

把本仓库内容拷到 home 下的插件目录：

```
<HERMES_HOME>\plugins\desktop-wallpaper\
├── dashboard\manifest.json
└── dashboard\plugin_api.py
```

然后在对应 profile 的 `<HERMES_HOME>\config.yaml`（或
`<HERMES_HOME>\profiles\<name>\config.yaml`）的 `plugins.enabled` 里加
一行 `- desktop-wallpaper`（信任门：dashboard 只加载登记过的插件）。
重启 Hermes。依赖：`fastapi`、`pydantic`、`Pillow`（Hermes 运行环境自带；
缺 Pillow 时亮度/缩略图功能降级为 500，基础列出不受影响）。

## 配置

| 项 | 说明 |
|---|---|
| 壁纸文件夹 | 默认 `<HERMES_HOME>\backgrounds`（跟随安装位置，不写死任何机器的路径）；设环境变量 `HERMES_WALLPAPER_FOLDER` 可改。文件夹不存在会自动创建 |
| 单图大小上限 | 12 MB（流式端点硬限制） |
| 支持格式 | jpg / jpeg / png / webp / gif / bmp / avif |

> 如果你在用 WallpaperEngine 等壁纸引擎：`/apply` 写的是 Windows 静态壁纸，
> 引擎自身的动态覆盖是否继续生效取决于引擎的行为，与本插件无关。

## API（挂载在 `/api/plugins/desktop-wallpaper/`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/folder` | 当前壁纸文件夹绝对路径 |
| GET | `/images` | 图片列表：`{name, size, lum}`（`lum` 为 0..1 或 null） |
| GET | `/image?name=` | 整图 data-URI + mime + lum（>12 MB 返回 413） |
| GET | `/thumb?name=` | 480 px 缩略图 data-URI（解码失败返回 422） |
| POST | `/import` | `{"path": "C:\\…\\x.png"}` 导入到文件夹，重名自动 `-N`；非图片 415 |
| GET | `/file?path=` | 任意绝对路径图片的 data-URI（fallback 通道） |
| GET | `/random` | 随机一张：`{name, lum}` |
| GET | `/selection` | 上次选择的壁纸名（无则 `null`） |
| POST | `/selection` | `{"name": "x.png"}` 记住选择 |
| GET | `/current` | Windows 当前桌面壁纸路径（注册表 `HKCU\Control Panel\Desktop`） |
| POST | `/apply?name=` | 把文件夹里的图设为 Windows 桌面壁纸 |

示例：

```powershell
# 列出图片库
curl http://127.0.0.1:<dashboard-port>/api/plugins/desktop-wallpaper/images

# 导入一张图并记住选择
curl -X POST http://127.0.0.1:<dashboard-port>/api/plugins/desktop-wallpaper/import `
     -H "Content-Type: application/json" -d '{\"path\": \"D:\\pics\\sunset.jpg\"}'
curl -X POST http://127.0.0.1:<dashboard-port>/api/plugins/desktop-wallpaper/selection `
     -H "Content-Type: application/json" -d '{\"name\": \"sunset.jpg\"}'

# 应用到 Windows 桌面
curl -X POST "http://127.0.0.1:<dashboard-port>/api/plugins/desktop-wallpaper/apply?name=sunset.jpg"
```

## 安全设计

- **路径穿越**：图片名走白名单校验（拒绝 `.`、`..`、`/`、`\`），只从壁纸文件夹内解析
- **大小**：12 MB 上限，防止超大图撑爆 data-URI 响应
- **内容**：导入必须通过 PIL 解码验证，扩展名骗不过去
- **`/file` 通道**：仅限绝对路径且扩展名在支持列表内（本机 dashboard 只监听回环地址）
- **`/apply` 写入面**：只能设置壁纸文件夹里的图，不能借道写任意路径

## 测试

```
python tests/test_wp.py
```

自包含（临时文件夹 + 自造测试图，不碰真实壁纸、不改桌面壁纸），
覆盖：列表/坏图 422/415 拒收/去重/8 线程并发导入/selection 往返/random/路径校验。

## 许可证

MIT — 见 [LICENSE](LICENSE)。
