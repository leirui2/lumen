# Lumen 流明

Windows 桌面看图器。一个窗口里同时对付三类格式：**DICOM 序列**、**相机 RAW**、**常见位图**。

设计目标只有一个：**大图不炸内存**。

---

## 为什么是 PySide6 而不是 C++

先量化过才决定。本机（Windows 11 / Ryzen 5 7640HS / 15.2GB）实测：

| 运行时 | 空窗工作集 | 私有提交 |
|---|---:|---:|
| 裸 CPython 3.13 | 18.0 MB | 9.4 MB |
| + tkinter 建空窗 | 29.0 MB | 15.1 MB |
| + PySide6 QApplication | 43.1 MB | 20.5 MB |
| Qt6 C++ release（经验值，本机无编译器未实测） | 22–28 MB | — |

语言差距约 15–20MB，而**一张 27Mpx 图就是 100MB 级**。省内存的胜负手在解码策略，不在语言。同一张 6000×4500 JPEG：

| 解码路径 | 增量内存 | 耗时 |
|---|---:|---:|
| 全量解 RGB | **+103.6 MB** | 176 ms |
| JPEG `draft()` 降采样 1/4 | **+6.5 MB** | 113 ms |
| QImage 全量（ARGB32） | +103.0 MB | 393 ms |
| 缩到 1600px | +7.3 MB | 48 ms |

DICOM 200 帧（512²×16bit）差得更狠：

| 读法 | 内存 | 耗时 |
|---|---:|---:|
| `ds.pixel_array` 全量 | **+100 MB / 峰值 +200 MB** | 19.6 ms |
| 按帧 seek + `frombuffer` | **+0.5 MB** | 0.5 ms |

**200 倍。** 所以本项目的核心不是"用什么语言"，而是这三条红线：

1. **UI 永远拿不到整图。** 所有像素访问走 `ImageSource.read/render(target_w=...)`，按视口需要降采样。
2. **16bit 全程 16bit。** 只在最后合成显示那一步查窗到 uint8，中间绝不转 float32（直接翻倍）。
3. **任何全量驻留都有上限。** 大图从 1:1 退回适应窗口时会重新按降采样解码，把全分辨率纹理释放掉（实测 182.4 → 145.4 MB）。

---

## 内存实录（本机）

| 阶段 | 工作集 | 私有提交 |
|---|---:|---:|
| python 启动 | 31.2 MB | 17.8 MB |
| + QApplication | 41.3 MB | 19.0 MB |
| MainWindow 空窗 | 132.1 MB | 68.1 MB |
| 载入 27Mpx JPEG（适应显示） | 147.0 MB | 81.4 MB |
| 载入 27Mpx JPEG（1:1 全分辨率） | 182.4 MB | — |
| 载入 60 帧 DICOM | 171.2 MB | 103.9 MB |
| 载入 16bit TIFF | 173.6 MB | 106.4 MB |

> **踩过的坑**：`numpy` 自带的 OpenBLAS 会按 CPU 逻辑核数（本机 16）预留工作区，**提交内存直接多 354MB**（370.7 vs 16.7）。看图全程一次 BLAS 都不调用。`lumen/__init__.py` 顶部在 import numpy 之前把 `OPENBLAS_NUM_THREADS` 等 5 个变量压成 1，提交内存从 421MB 降到 68MB。
>
> 另外：工作集里约 60MB 是 Qt 共享 DLL 的只读页（跨进程共享），任务管理器看到的数字会偏大，看私有提交更准。

### 降采样必须全图参与（一个真实事故）

早期 `downsample` 用「步长切片 + 裁边」实现：

```python
sy = max(1, h // new_h)     # 3072 → 1553 时 = 1
sx = max(1, w // new_w)
out = arr[::sy, ::sx]       # 步长为 1，根本没缩小
out = out[:new_h, :new_w]   # 于是裁掉的是右下角
```

**只要目标宽 > 原图一半，输出就退化成"原图左上角的直接复制"。** 现场表现极具迷惑性：左侧缩略图完全正常（缩得狠，步长 ≥2，恰好绕过），但主视图按窗口宽度解码（约原图 50%）时，大图只有左上角。

现在分两条路径：

| 场景 | 做法 | 3072² → |
|---|---|---:|
| 缩得狠（目标 ≤ 原宽 1/3） | 整数步长切片 `arr[::sy, ::sx]` | 0.4 ms（→300） |
| 缩得浅（目标 > 原宽 1/3） | **整数盒式平均** `reshape + mean(axis=(1,3))` | 19 ms（→1553） |

盒平均初版用 `np.add.reduceat`，同尺寸要 **275 ms**（逐切片串行），换 `reshape + mean` 后 **19 ms**，快 14 倍。

`tests/test_downsample.py` 用四象限可辨识合成图 + 穷举 `target_w`（含非正方形、uint8、RGB、dtype 保真）锁住这条规则——**任何"先切后裁"的实现都会被立刻抓住**。

---

## 批量导出

工具栏「导出当前图…」（`Ctrl+E`）与「批量导出文件夹…」（`Ctrl+Shift+E`），支持单个文件或当前文件夹全部可识别文件。

### 画质：会不会失真

**结论：选 PNG / TIFF 就是逐像素无损；选 JPEG / WebP 才有损，且可以按质量档控制。**

用你那批 3072×3072 的真实 DR 图（源 18.0 MB）实测：

| 输出 | 大小 | 画质 |
|---|---:|---|
| **16bit PNG** | 12.59 MB | **逐像素完全相同，最大差值 0** |
| **16bit TIFF**（LZW） | 20.07 MB | **逐像素完全相同** |
| **8bit PNG** | 4.80 MB | **与屏幕所见完全相同**，256/256 灰阶，std 59.6 |
| JPEG q=100 | 4.85 MB | PSNR 58.5 dB（几乎无损） |
| JPEG q=96 | 2.85 MB | PSNR 46.5 dB |
| JPEG q=92 | 1.83 MB | PSNR 44.0 dB（肉眼难辨） |
| JPEG q=85 | 1.31 MB | PSNR 41.8 dB |
| JPEG q=75 | 0.92 MB | PSNR 39.8 dB |

PSNR > 40 dB 通常认为肉眼无差。要零损失就选 **PNG 或 TIFF**，它们是无损压缩。

### 16bit 与 8bit 的区别（重要）

| | 写入内容 | 用途 |
|---|---|---|
| **16bit（PNG/TIFF）** | **原始像素值**，不套窗宽窗位 | 归档、二次分析、给别的软件重新调窗 |
| **8bit（所有格式）** | 屏幕所见，已套窗宽窗位，256 级灰阶 | 写报告、发微信、做 PPT |

16bit 是"原始数据"，8bit 是"看的样子"。**窗宽窗位是显示语义，写进 16bit 文件就变成破坏性修改了**，所以 16bit 导出不做窗映射。

JPEG / BMP / WebP **不支持 16bit**（容器规格所限），选了也不给，只在 PNG / TIFF 下提供 16bit 选项。

### 其他选项

| 选项 | 说明 |
|---|---|
| 限制长边 | 按需缩到指定像素，0 = 原始尺寸不缩放 |
| 命名 | 原名（仅换扩展名）/ 序号 `0001` / 前缀 + 序号 |
| 同名文件 | 自动加序号 / 跳过 / 直接覆盖 |
| 多帧展开 | 多帧 DICOM 拆成 `_f001`、`_f002`… |
| 窗宽窗位 | 每张自动窗 / 锁定当前窗 / 不做窗映射 |

### 性能与内存

逐张处理，绝不批量驻留。20 张 3072² 的 DR 图：

- 8bit PNG 批量导出 **3.1 秒**，内存增量 **+100 MB**（多线程最多 6 张同时解码）
- 若一次读进全部 20 张的 16bit 数据，需要 3.6 GB

导出在后台线程跑，有进度条和逐文件日志，可随时中止。

---

## 打包与自动发布

仓库地址：<https://github.com/leirui2/lumen>

### 三种触发方式

| 触发 | 结果 |
|---|---|
| 推送到 `main` | 自动构建三平台并发布**预发布版**，版本 `0.1.0.<构建号>` |
| 打 tag `v0.1.0` | 自动构建并发布**正式版**，版本取 tag，标记为 latest |
| Actions 页面手动运行 | 可指定版本号与是否预发布 |

```bash
# 发正式版
git tag v0.1.0
git push origin v0.1.0
```

### 每个平台产出两种形态

**免安装版**（你要的 portable）—— 解压/双击即用，不写注册表、不装依赖：

| 系统 | 免安装 | 说明 |
|---|---|---|
| Windows x64 | `windows-x64-portable.exe` | 单文件 64MB，双击即用 |
| Windows x64 | `windows-x64.zip` | 目录版，解压后运行 `Lumen.exe` |
| macOS arm64/x64 | `macos-*-portable.zip` | 解压双击 `Lumen.app` |
| Linux x64 | `linux-x64-portable` | 单文件，`chmod +x` 后运行 |
| Linux x64 | `linux-x64.AppImage` | 免安装，双击或 `chmod +x` 后运行 |

**安装版** —— 有开始菜单、文件关联、卸载入口：

| 系统 | 安装包 | 说明 |
|---|---|---|
| Windows x64 | `windows-x64-setup.exe` | Inno Setup，装到用户目录无需管理员 |
| macOS | `macos-arm64.dmg` / `macos-x64.dmg` | 拖进 Applications |
| Linux x64 | `linux-x64.deb` | `sudo dpkg -i` |

所有产物附 `SHA256SUMS.txt` 校验。

### 工作流结构

```
.github/workflows/
├─ ci.yml       # 每次推送：3 系统 × 2 Python 版本跑测试 + ruff
├─ build.yml    # 可复用：构建三平台 6 种产物（被 release.yml 调用）
└─ release.yml  # 定版本 → 调 build → 收集产物 → 发 Release
```

### 踩过的坑（改 workflow 前必读）

1. **workflow 顶层的 `name` / `run-name` 不能引用 `matrix` 上下文。**
   写成 `name: Build (${{ matrix.name }})` 会让整个文件校验失败，表现为
   run 里 `jobs=0`、工作流名显示成 `.github/workflows/build.yml` 路径。
   `matrix` 只能在 job 内部用。

2. **Python 代码不要塞进 bash heredoc。**
   正则里的 `['"]`、f-string 的引号会被 shell 吃掉，报
   `syntax error: unexpected end of file`。版本解析因此独立成
   `tools/ci_version.py`。

3. **Linux runner 必须设 `QT_QPA_PLATFORM=offscreen`**，否则
   `QApplication` 构造即 abort，测试全挂。

4. **release 不能用 `cancel-in-progress: true`。**
   连续推送时新 run 会取消旧 run，而 macOS runner 排队最久，每次都是它
   被掐掉（1 秒内 cancelled），产物永远出不来。发布任务要用带 `run_id`
   的独立 group。CI 则可以取消旧的——它便宜。

5. **`lumen.spec` 必须入库**（`.gitignore` 里的 `*.spec` 规则要放行），
   它是手写配置，不是自动生成的。

6. **Inno Setup 的三个路径陷阱**（都在本地实编译才暴露）：
   - `LicenseFile` / `SetupIconFile` / `OutputDir` 相对 **.iss 所在目录**
     （`packaging\windows\`）解析，要写 `..\..\` 前缀；
   - `SourcePath` 是 ISCC 预定义**只读**变量，不能赋值；
   - `[Files]` 的 `Source` 相对基准同样是 .iss 目录，所以
     `MySourceDir` 一律传**绝对路径**。
   - 另外 `Languages\` 下没有 `English.isl`，英文/中文都在 `Default.isl`。

7. **QSS 的相对路径基准是进程工作目录，不是样式表所在目录。**
   下拉箭头、勾选标记这类图片要走 `url()`，必须用绝对路径。
   `theme.py` 在导入时把 `lumen/resources` 解析成绝对路径再插进样式表，
   打包后靠 `sys._MEIPASS` 定位。

8. **QSS 的 border 三角技巧在 Fusion 下不渲染。**
   给 `::down-arrow` 写 `border-*: transparent` + `border-top: 4px solid`
   这种做法，实测出来的是一块空白方块。必须用真实图片资源。

9. **下拉弹层是独立顶层窗口。** 不写
   `QComboBox QAbstractItemView { ... }` 就用系统默认配色，
   深色主题下选中项与背景同色，几乎看不见。

### macOS runner 在部分账户不可用

本仓库实测：36 个 macOS job 中 **0 个成功**，33 个 cancelled、3 个排队。
取消特征很具体——`runner_name` 为空、`steps` 为空、
`started_at` 与 `completed_at` 在同一秒，即 job 根本没分配到机器就被撤了。
这是账户层面的 macOS runner 可用性限制，不是 workflow 写错。

因此：

- `build.yml` 给矩阵加了 `experimental` 标记，macOS 两条 `continue-on-error`；
- `ci.yml` 的 macOS 测试同样可选；
- `release.yml` 的 publish 用 `!cancelled()` 放宽，部分平台失败也发布已有产物。

**Windows 与 Linux 的包会正常发出来；macOS 一旦拿到 runner 就自动恢复，无需改配置。**

### 本地验证安装器

```powershell
# 1. 先构建目录版
$env:LUMEN_BUILD_MODE="onedir"
python -m PyInstaller lumen.spec --noconfirm --clean --distpath dist

# 2. 编译安装包（需要 Inno Setup 6）
powershell -File packaging\windows\test_installer.ps1
```

实测：目录版 153.6 MB → 安装包 **45.2 MB**（lzma2/max 压缩），编译 52 秒。
Inno Setup 可能装在 `%LOCALAPPDATA%\Programs\Inno Setup 6\` 而非
`Program Files`，脚本会逐个探测。

### 本地构建

```powershell
python -m pip install -e ".[dev]"
python -m pip install pyinstaller
python tools/make_icon.py

# 免安装单文件
$env:LUMEN_BUILD_MODE="portable"
python -m PyInstaller lumen.spec --noconfirm --clean --distpath dist

# 安装版目录
$env:LUMEN_BUILD_MODE="onedir"
python -m PyInstaller lumen.spec --noconfirm --clean --distpath dist
```

实测体积（Windows）：v0.1.x 便携单文件 64.1 MB、目录版 153.6 MB；**v0.2.0** 内置 pylibjpeg 三包 + rawpy + pillow-heif 后目录版 199 MB、**安装包 52.5 MB**（lzma2/max，编译 60 秒）。CI 与本地产物依赖一致（`lumen.spec` 缺任一解码器会直接让打包失败）。

---

## 版本号

版本号的唯一来源是 `lumen/_version.py` 的 `VERSION` + `BUILD_NUMBER`：

```
VERSION      = "0.1.0"
BUILD_NUMBER = 16          →  对外版本号 0.1.0.16
```

CI 打包**前**会调用 `tools/stamp_version.py <版本>` 把版本写进源码，随 PYZ 编进 exe：

```bash
python tools/stamp_version.py 0.1.0.16   # 写入
python tools/stamp_version.py --show     # 查看
```

拆分规则（末段≥4 位时当构建号）：`0.1.0.16 → ("0.1.0", 16)`，`0.2.0 → ("0.2.0", 0)`。

### 查版本：`--version`

```powershell
Lumen.exe --version
```

```
Lumen v0.1.0.17
version=0.1.0.17
platform=windows x64
install_kind=portable
frozen=True
```

打包成 windowed exe 时 stdout 不可见，所以同时写一份到 `%APPDATA%\Lumen\version.txt`。这是排查「装完版本号没变」最快的办法——直接看 `frozen=True` 那行的版本。

> **踩过的坑（用户反馈"装完最新版仍显示 v0.1.0"）**，两个问题叠加，会造成**无限提示更新**：
>
> 1. **`build.yml` 从未把版本号写进源码。** 版本只用在产物**文件名**上，exe 内部的 `_version.py` 永远是 `0.1.0`。所以下载 `.16` 装完，关于对话框还是 `v0.1.0`。
> 2. **`lumen/__init__.py` 里 `__version__ = VERSION`，把 `BUILD_NUMBER` 丢了。** 即使注入了版本，更新检查拿到的仍是 `0.1.0`，永远认为 `0.1.0.16` 更新 —— 装多少次都提示，死循环。
>
> 现在 `__version__ = version_string()`（含构建号），CI 在跑测试前就注入版本，`tests/test_version.py` 用 16 个用例锁住「注入后 `is_newer(tag, __version__)` 必须为 False」这条判据。

---

## 自动抠图（纯色背景转透明）

菜单 **视图 → 自动抠图…**（`Ctrl+K`），或批量导出对话框里勾选「启用抠图」。

适合"背景是确定的纯色"的场景：工业相机拍的白/黑底、扫描件的纸白底、抠好的素材图。

### 三步算法（`lumen/core/cutout.py`，纯 numpy）

1. **估计背景色**：取图像四边一圈像素的**逐通道中位数**。用中位数不用均值——物体压到某个边角时，边框里仍有大量背景像素，均值会被带偏。
2. **算相似掩码**：每像素与背景色的**各通道最大差** ≤ 容差即算"像背景"。用最大差（不是平均差），才不会把"整体接近但某个通道差很多"的物体吃掉。
3. **只去掉与图像边缘连通的背景**：🔴 这是关键。纯色物体内部可能与背景同色（白底上的白色标签），不限制连通性会把物体一起挖空。

### 关键取舍：连通域用扫描线，不用 scipy

`numpy` 没有连通域标记，Pillow 也没有。两条路：

| 方案 | 实测 2000² | 评价 |
|---|---:|---|
| 逐轮扩散（numpy 腐蚀） | **3.87 秒** | 轮数 = 背景深度，2000 轮 × 4M 像素 |
| 扫描线 + 并查集 | **642 ms** | 只扫一遍，段数少时很快 |

扫描线实现见 `_label_components`。**没引入 scipy** 是刻意的——为一个功能加 30MB 依赖不值得。

随机噪点这种极端情况（36 万个连通段）扫描线会退化到几秒，但真实"近纯色背景"不会出现随机噪点。

### 参数

| 参数 | 范围 | 说明 |
|---|---|---|
| 容差 | 0–255 | 越小越严格。24 是对纯色背景的常用起点 |
| 边缘羽化 | 0–64 px | 0 = 硬边；1–2 能消掉锯齿 |
| 连通域 | 推荐 / 激进 | 推荐只去掉与边缘连通的；激进会连物体内部的同色区域也挖掉 |
| 裁掉透明边 | 开关 | 导出时裁掉四周全透明的区域 |

### 限制与取舍

- **只做 8bit。** 抠图是**显示语义**（"看起来像什么颜色"），16bit 原始数据不做处理——那会破坏归档数据。批量导出里选 16bit + 抠图会被明确拒绝。
- **只有 PNG / TIFF / WebP。** JPEG / BMP 没有 alpha 通道，导出会被拒绝而不是静默丢掉透明。
- **抠图取原始全分辨率像素**，不是屏幕上降采样过的——缩放后容差就没有意义了。
- 不做边缘检测/羽化重建/去色边等高级抠图（那是 PS 的活）。这里是"纯色背景"这一种确定场景。

实测（1200×1200 白底 + 圆形物体 + 物体内部一个同色白圆）：去掉 74.5%，**白圆区域 alpha 最小值 255**（完全没被误删）。

---

## 窗口行为：X = 直接退出，不驻留托盘

Lumen 要**替换系统原版看图软件**（原版兼容格式少），当默认看图程序时驻留通知区很奇怪——用户按 X 就该关掉，而不是"进程还在但找不到"。

| 动作 | 结果 |
|---|---|
| **点 X** | **立即退出程序**，不留托盘图标、不驻留后台 |
| 最小化 | 缩到任务栏（标准行为，不弹气泡） |
| `Ctrl+Q` | 退出 |

想恢复托盘行为（常驻后台、关闭收进通知区），在 `%APPDATA%\Lumen\settings.json` 里写：

```json
{ "show_tray_icon": true, "close_to_tray": true }
```

开着 `show_tray_icon` 时：单击托盘图标切换显示/隐藏，双击显示窗口，右键菜单有"显示主窗口 / 打开文件 / 打开文件夹 / 退出"，最小化到托盘时第一次会气泡提示。

> **旧行为的坑（用户反馈"最小化后桌面找不到图标"）**，两个原因叠加：
> 1. **`MainWindow` 从未调用 `setWindowIcon()`。** 只在 `QApplication` 上设了图标，而主窗口在部分平台不继承它——任务栏和托盘都显示空白方块。修法是在窗口构造时显式绑定 `app.make_icon()`（内含 7 个尺寸 16→256）。
> 2. **完全没有托盘实现。** 最小化后只剩任务栏一项，很容易"找不回来"。
>
> `tests/test_tray.py` 锁住：图标必须**同时**含小尺寸（≤32，任务栏）和大尺寸（≥48，Alt-Tab）；以及"默认不驻留托盘、点 X 直接退出"这条新行为。

---

## 设为默认看图程序

菜单 **文件 → 设为默认看图程序…**

安装包默认勾选「关联图片与 DICOM 文件」，覆盖 52 种格式：

- **图片**：jpg / jpeg / png / bmp / gif / webp / tiff / ico / svg / psd / heic / avif / jxl …
- **DICOM**：dcm / dicom / ima / dc3
- **相机 RAW**：cr2 / cr3 / nef / arw / raf / orf / rw2 / dng / pef / srw …

**做法**：只写 `HKCU\Software\Classes\.ext → Lumen.Image` 这类映射（用户级、无需管理员、不破坏系统自带的 `.jpg`），并新建专属 ProgID `Lumen.Image` / `Lumen.Dcm` / `Lumen.Raw`。双击这些文件就走 Lumen，"打开方式"菜单里 Lumen 也是一等公民。

> ⚠️ **绝对不要写 `UserChoice`**。它是 Windows 独占管理的键（`Hash` 由系统用版本相关算法 + 机器特定密钥算出），程序算不对必然被拒绝——**实测每个扩展名写一次就弹一次窗，52 个扩展名弹了 70 多次，用户只能重启电脑**。这是本项目踩过的最严重的事故。
>
> 所以 `lumen/core/assoc.py` 有一道**硬护栏**：`_reg()` 遇到任何含 `UserChoice` 的调用直接抛异常，让它不可能被再次绕过。
>
> 真正"设为默认应用"必须由**用户**在「设置 → 默认应用」里点一下（Windows 的安全设计，程序抢不走）。菜单会帮你把那个设置页打开。

> **另一个坑：用 `reg.exe` 传带反斜杠的 key 会静默建出错误的键**。实测 `subprocess.run(["reg","add",base,"\\shell\\open\\command",...])` 返回 "Invalid syntax"，而 `cmd /c reg ...` 同样失败——命令行解析会吃掉 `\c` / `\o` 序列，结果少建出一个字符变成 `\shell\opencommand`，表现为 `ftype Lumen.Image` 报 "not found"。改用 **winreg API**（真正的 API，无命令行转义）+ 子路径拼进 key 才解决。

---

## 单实例：再点图标不会开第二个

用 `QLocalServer`（命名管道 / Unix domain socket）做单实例守卫：

- 启动时先探测是否已有实例；
- 有 → 把"要打开的文件"转发过去、把旧窗口叫到前台，然后**本进程直接退出**；
- 没有 → 正常启动并开始监听。

顺带的好处：从资源管理器双击 `a.dcm` 时，如果 Lumen 已在运行，文件会**交给已有窗口打开**，而不是另起一个。

> **三个坑**（都是实测才暴露的）：
> 1. **探测连接会被当成真实请求。** 早期版本用主通道探测，服务端把它当成一次"打开文件"的请求，白 emit 一次 `activated`（表现为点图标时窗口无谓地闪一下）。现在探测走独立的 `.probe` 通道。
> 2. **`notify_existing` 不能等对方回执。** 原来调 `waitForReadyRead` 等处理完，会阻塞事件循环——同进程测试时服务端 `newConnection` 永远派发不出去，表现为"通知成功但对方收不到"。发完就走。
> 3. **`disconnected` 与 `readyRead` 会各来一次。** 不去重就 emit 两次 `activated`，窗口反复 raise 闪烁。用 `id(conn)` 集合去重而不是 Qt 动态属性——断开的 socket 可能已被回收，`setProperty` 会静默失败。

---
## 自动更新

菜单 **帮助 → 检查更新…**（`Ctrl+U`），或程序启动 3 秒后自动静默检查（可在设置里关闭）。

### 两种形态，两种行为

自动更新最麻烦的地方在于**程序不能替换正在运行的自己**。所以按安装类型分流：

| 当前形态 | 判定依据 | 点"下载"之后 |
|---|---|---|
| **安装版** | 同目录有 `unins*.exe`；或在 `Program Files` / `%LOCALAPPDATA%\Programs` 下 | 下载 → 校验 → **自动拉起安装程序**，Lumen 先退出，装完即新版 |
| **免安装版** | 其余情况（portable.exe、AppImage、源码运行） | 下载 → 校验 → **提示文件位置**，需手动替换 |

安装版的自动化细节：Windows 上由生成的 `%TEMP%\lumen_update.bat` 先轮询主进程 PID，等它退出后再启动安装包（`tasklist /FI "PID eq N"` 循环）——不这样做，exe 被自己占用，安装会失败。

### 版本发现走 release 列表，不走 `/releases/latest`

这是一个真实踩过的坑：**本项目 main 推送生成的全是 prerelease，而 GitHub 的 `/releases/latest` 只返回非预发布版，那个端点恒 404**。

第一版实现里，列表分支判定"无更新"返回 `None` 之后又继续往下打 `latest`，于是把「已是最新」误报成「检查失败」。现在：

- 拉 `/releases?per_page=30`，自己筛 `draft`、按版本号排序取最高；
- 列表拿不到才退回 `latest`，且失败时安静返回 `None`（静默检查不该弹错误框）；
- 仓库一个 release 都没有时才抛明确错误。

### 安全

- **SHA256 必校验**：从 Release 的 `SHA256SUMS.txt` 取对应条目，逐字节比对，不匹配立刻删除并报错。
- **不静默安装**：下载完成后还要再确认一次才启动安装器。
- 下载走 `%LOCALAPPDATA%\Lumen\update\`，下次检查前清掉旧包与 `.part` 残留。

### 关闭自动检查

```powershell
$env:LUMEN_NO_UPDATE_CHECK = "1"    # 本次运行不检查
```

或在 `%APPDATA%\Lumen\settings.json` 里写 `"check_update_on_start": false`。
选择"跳过这个版本"会把版本号记进 `skipped_version`，同一版本不再提示。

---

## 抠图编辑器（自动 + 手工修边）

菜单 **视图 → 抠图编辑器…**（`Ctrl+K`）。

| 能力 | 说明 |
|---|---|
| **自动抠图** | 纯色/近纯色背景转透明：容差、羽化、连通域策略三档可调 |
| **手工修边** | 在自动结果上用画笔擦除误留的背景、恢复误删的前景 |
| **缩放 / 平移** | 滚轮缩放（锚定鼠标）、拖拽平移、适应窗口 |
| **撤销 / 重做** | `Ctrl+Z` / `Ctrl+Y`，只存受影响区域（上限 60 步） |
| **导出** | 透明 PNG，可选裁掉透明边 |

### 快捷键

| 键 | 作用 |
|---|---|
| `E` | 擦除背景 |
| `B` | 恢复前景 |
| `Ctrl+Z` / `Ctrl+Y` | 撤销 / 重做 |

### 两个关键设计

**1. 编辑的是「掩码」不是「像素」。** 手动修边只改 alpha 通道，RGB 永远是原始像素 —— 反复涂抹不会有画质劣化，颜色也永远准确。

**2. 视图持有全分辨率掩码，内部降采样做预览**（最长边 1400）。
- 鼠标坐标 → 图像坐标的换算只在一处，不会错位
- 预览重建只处理小图（几毫秒）
- 保存时直接用全分辨率掩码，不需要重算

> **踩过的坑**：
> - 旧版预览用 `QLabel.setPixmap()` —— **QLabel 不会缩放超出自身尺寸的图**，
>   大图只显示左上角且不能缩放。改成 `QGraphicsView` 才解决。
> - 撤销栈曾存"修改后"的区域，撤销等于没撤销。现在视图在修改**前**
>   通过 `beforePatch` 信号把快照发出去。
> - `mapToScene` 不接受 `QPointF`（PySide6 只有 `QPoint` 重载），
>   必须先取整 —— 这个坑 Lumen 在主视图里踩过一次，这里又踩一次。

### 超大图（10000²）

超过 **1200 万像素**的图自动走**流式路径**：

| | 全量解码 | 流式 |
|---|---:|---:|
| RGB 驻留 | 286 MB | 0（按行带读） |
| int16 中间数组 | 572 MB | 0（逐行算） |
| alpha | 95 MB | 95 MB（分块，只分配碰过的块） |
| **峰值** | **~950 MB** | **~150 MB** |

- **行带读取**：`RasterSource.read_bands(512)` 用 Pillow `crop` 按行带取，源图不整份驻留。
- **两遍扫描**：背景色要从边框估，边框在流末尾 → 必须先扫一遍取样本，再扫一遍算段。
  所以 `build_alpha_streaming` 要的是 **`band_factory`（能再开一次流的可调用对象）**，不是生成器。
- **分块掩码**：`TiledMask` 按 1024² 块懒分配，没碰过的块不占内存。
- **行带写 PNG**：`png_writer` 自己拼 PNG 块（zlib + CRC32），峰值只多一个行带；
  实测与 Pillow 输出**逐像素完全一致**。

> 注意：**分块对小图反而更费**（2000² 正好 4 块 = 4MB，与全量持平）。
> 所以阈值以下仍走普通路径。

### 限制

- **只做 8bit。** 抠图是显示语义（按颜色判定背景），16bit 原始数据不做 —— 会破坏归档数据。
- 流式路径要求源是 `RasterSource`（PNG/JPEG/TIFF/BMP/WebP 等）；DICOM 的抠图走普通路径。

---

## 支持的格式

| 类别 | 格式 | 说明 |
|---|---|---|
| 位图 | JPEG PNG BMP GIF WebP TIFF ICO TGA PPM/PGM PSD SVG | **HEIC/HEIF 内置**（pillow-heif）；AVIF 需装可选 `pillow-avif-plugin`；JXL 需对应 Pillow 插件 |
| DICOM | `.dcm` `.dicom` `.ima` 单帧 + 多帧增强型 | **内置** pylibjpeg 解码：未压缩 / JPEG Baseline & Lossless / JPEG-LS / JPEG2000 / RLE，压缩多帧按帧解码 |
| 相机 RAW | CR2 CR3 NEF ARW RAF ORF RW2 PEF DNG SRW 3FR IIQ X3F 等 24 种 | 头解析零依赖；**内置 rawpy 像素解码**（可选 demosaic 算法与半尺寸） |
| 无头 / 有头 RAW | `.raw` `.bin16` `.gray16` | 参数来源：本次指定 > 同名 `.raw.json` > 自描述文件头（IRAW / TIFF / DNG）> 已知规格推断（前缀 PE/PP/PF、字节数表）；都确定不了才弹「RAW 参数」框；工具 → RAW 参数… 可随时改 |

### 裸 RAW 的打开流程（仿 ImageJ 的 Import → Raw）

`.raw` 是通用后缀，宽高可能写在文件头里、上次保存的 `.raw.json` 里，或者只能靠人告诉软件。
Lumen 按下面的优先级取参数，**能确定就直接打开（不弹框）**，都不行才弹「RAW 参数」框：

1. **本次显式指定的参数**：菜单「工具 → RAW 参数…」确认的改动，本次打开优先；
2. **描述文件**：同名 `<文件名>.raw.json`（或 `.json`）—— 上次点「保存参数」留下的配置；
3. **自描述文件头**：
   - `IRAW` 头（magic `IRAW` + 版本 + 偏移 + 宽高 + 位深 + 通道 + 字节序），读出参数直接打开；
   - TIFF / DNG 容器（魔数 `II*\0` / `MM\0*`，常见于沿用 `.raw` 后缀的相机 RAW）：IFD0 带
     `DNGVersion` 标签的走相机 RAW 解码（rawpy），普通 TIFF 走位图解码（Pillow）；
4. **自动推断**：文件名前缀 `PE/PP/PF`（1000×1500 / 1200×1650 / 1300×1800）或已知规格字节数
   （3,000,000 / 3,960,000 / 4,680,000）—— 只有「推算字节数 == 文件实际大小」才算命中；
5. **都没有**：弹「RAW 参数」框，预填 1000×1500 并提示「未识别到已知规格，请按厂家参数填写」。

信息面板的「尺寸来源」会写明实际用的是哪一种（`文件头 IRAW v1` / `sidecar：x.raw.json` /
`按文件大小…推断` / `打开时手动指定`）。

### 「RAW 参数」框（手动查看 / 修改）

菜单 **工具 → RAW 参数…** 可随时打开当前裸 RAW 的参数对话框（预填当前生效参数）：
可改宽 / 高 / 位深 / 通道 / 字节序 / 文件头偏移，实时校验
`偏移 + 宽×高×通道×字节 == 文件大小`，不吻合（不足或多出）时「确认打开」与「保存」都不可点。

- **确认打开**：按当前参数打开（仅本次生效，不往磁盘写文件）。
- **保存参数到 `<文件名>.json`**：点一下即物理写盘（sidecar）；之后再打开同一文件，
  参数来源就是「描述文件」。元数据 / 缩略图缓存同步失效。

显示时高位深灰度会先剔除 0（四角遮罩 / 无效区）与 20000 占位码，再在有效像元内取
P0.5~P99.5 做映射 —— 不用全图 min/max，否则 0 黑边会把有效区压进 8bit 的二十来个灰阶（发白）。

#### sidecar 模板

```json
{
  "width": 4096,
  "height": 3000,
  "bit_depth": 12,
  "channels": 1,
  "byte_order": "little",
  "header_bytes": 0,
  "stride_bytes": null,
  "pattern": "RGGB",
  "layout": "interleaved"
}
```

除 `width` / `height` 外都可省。`bit_depth` 填数据容器位宽（工厂 16bit 容器就填 16，不要填 14）。

### DICOM 窗宽窗位的自动校正

工业 DR 图经常带着**错误的窗宽窗位标签**。实测一张 3072² 背光板图：标签写 `WC=33497 WW=60043`，而像素的 p1–p99 只落在 `4251–11442`（跨度 7191）。数据全在窗内，映射后却只占用 256 级里的十几级，打开就是一片黑。

`_try_tag_window()` 会校验标签值再决定用不用：

- 落进窗的像素要 ≥ 90%
- 数据的有效跨度（p99−p1）至少占窗宽的 **50%**（判据叫"动态范围利用率"）

任一条不满足就回退到按 1%/99% 百分位自动定窗。上面那张图自动窗后灰度标准差从 **7.0 → 58.0**，256 级灰阶全部用上。

医学影像的窗通常合理，因此不是一律丢弃标签，而是逐文件校验。

---

## 操作

| 动作 | 快捷键 |
|---|---|
| 打开文件 / 文件夹 | `Ctrl+O` / `Ctrl+Shift+O` |
| 上一张 / 下一张 | `PgUp` `←` / `PgDown` `→` |
| 适应窗口 / 1:1 | `0` / `1` |
| 放大 / 缩小 | `Ctrl+=` / `Ctrl+-` |
| 左转 / 右转 90° | `R` / `Shift+R` |
| 重置视图 | `Ctrl+0` |
| 全屏 | `F11` |
| 多帧上一帧 / 下一帧 | `[` / `]` |
| 透明棋盘格开关 | `Ctrl+B` |
| **色彩管理开关 (ICC)** | `Ctrl+I` |
| **重置窗宽窗位**（DICOM） | `Ctrl+R` |
| **调窗：右键拖拽** | 水平=窗宽，垂直=窗位 |
| **自动抠图** | `Ctrl+K` |
| **多帧播放 / 暂停** | `空格` |
| **长度测量 / 角度测量 / 矩形 ROI** | `M` / `Shift+M` / `Ctrl+M` |
| **清除测量** | `Ctrl+Shift+M` |
| 检查更新 | `Ctrl+U` |
| 真正退出 | `Ctrl+Q` |

滚轮缩放锚定鼠标位置；双击在「适应」和「1:1」之间切换；文件/文件夹可以直接拖进窗口（**支持多选，同目录整批进列表**）。测量模式下左键用于画标注，按住**中键**可随时平移画面。

### 多帧序列播放与预读（P0-2）

多帧 DICOM（CINE CT/MR、动态 DR）和动态 GIF/TIFF 都支持播放：

- **空格**或在「序列」菜单点「播放序列」开始/暂停；到末帧循环回第 0 帧（cine loop）。
- 状态栏出现播放按钮与**帧率数字框（1–60 fps）**，调完立即生效并记住设置（`playback_fps`）。
- 后台线程预读**当前帧 ±32 帧**，上限 192MB；切帧优先命中缓存，播放时内存不随总帧数增长。
- 调窗拖拽期间暂停预读并在拖完后按新窗重建；换文件/换视口宽度缓存自动作废。

### 测量工具（P1-1）

「工具」菜单：长度、角度、矩形 ROI（快捷键见上表），叠加层固定像素绘制，不随缩放变粗：

- **长度**：按住左键拖动，输出像素长度；有 `PixelSpacing` 时同时给出 mm。
- **角度**：依次点 3 个点（第 2 个是顶点），显示度数与小圆弧。
- **矩形 ROI**：拖出区域，统计面积（px² / mm²）、均值、标准差；均值/标准差按 DICOM `RescaleSlope/Intercept` 换算到物理值（如 CT 的 HU）空间。
- 有 `PixelSpacing`（或 `ImagerPixelSpacing` / `NominalScannedPixelSpacing`）才能换算物理单位；x 用列间距、y 用行间距。
- 超大图（超过 `max_full_pixels`）ROI 统计自动改用 1024px 宽降采样原始值并折算面积，不做全量读取。
- `Esc` 优先取消草稿/退出测量模式，**不会误关窗口**；「清除测量」一次清空当前图标注。

### 伪彩与 DICOM VOI LUT（P1-2）

「视图 → 伪彩」子菜单：**灰度 / 灰度反相 / 热力 / 彩虹**，也可选文件自带的 `VOILUTSequence`（显示为「VOI LUT：名称」）：

- 伪彩是 256 项 × 3 通道 uint8 查表，在窗口映射之后一次 `lut[gray]` gather 完成；只对灰度结果生效，彩色图忽略。
- VOI LUT 按 DICOM 语义**先 RescaleSlope/Intercept 再查表**；16bit 输出的 VOI LUT 自动压到 8bit 显示；坏条目跳过不挡看图。
- 伪彩只影响显示，**不写入导出文件**；选择会记在 `settings.json` 的 `colormap`。

### 直方图面板（P1-4）

右侧「信息」栏顶部是**可折叠直方图**（点标题「▾ 直方图」收起/展开）：

- 数据来自当前显示数组的 256 级灰度分布；RGB 取整数亮度 `(77R+150G+29B)>>8`。
- 纵轴 `log1p` 缩放，避免工业 DR 的大面积暗背景把峰值拉成一堵墙；大图抽样到 ≤100 万像素，调窗拖拽时**实时刷新**。
- 当前文件出错/清空时直方图同步清空。

### RAW 解码选项（P1-3）

「工具 → RAW 解码选项…」或在 `%APPDATA%\Lumen\settings.json` 里改：

| 设置项 | 取值 | 说明 |
|---|---|---|
| `raw_demosaic` | `AHD`（默认）/ `DCB` / `VNG` / `PPG` / `LINEAR` | 非法值回退 AHD；`rawpy` 不存在该枚举时同样回退 |
| `raw_half_size` | `false`（默认）/ `true` | 强制 `half_size`：像素数 1/4，省约 4 倍内存/时间 |

目标显示宽度 ≤ 原宽一半时仍会自动启用 `half_size`；改完选项后当前 RAW 立即按新参数重解。

### 异常兜底（P0-3）

磁盘满、文件被占用、无权限、只读、断网、超时、返回内容不是 JSON 等失败统一由 `core/errors.friendly_error()` 翻译成人话（保留原始错误），覆盖：

- **解码/加载**：`_load_file` / `_reload` 任何异常只显示错误页，不炸窗口；压缩 DICOM 缺解码器给“装什么/怎么装”的提示。
- **批量导出**：输出目录是文件/建不出来在启动前就报可读错误；逐文件失败记录原因并删除半截输出；进度回调异常不影响导出；关闭对话框时若线程仍在跑则等待并自动关窗，避免销毁运行中的 QThread。
- **缓存**：SQLite 目录不可写或 `index.db` 损坏时退化为“无缓存”，看图主流程照常工作。
- **自动更新**：下载目录不可建、磁盘满、落盘被占用、网络中断/超时、HTML 拦截页、校验文件读不到都给可读提示；本机写入类失败立即终止，不白白重试各镜像；`.part` 清理失败不会盖住原始错误。

### 右键拖拽调窗（DICOM）

放射科的标准阅片动作：

| 拖拽方向 | 效果 |
|---|---|
| 向右拖 | 窗宽增大 → 对比度降低（画面变"平"） |
| 向左拖 | 窗宽减小 → 对比度提高 |
| 向下拖 | 窗位降低 → **画面变亮** |
| 向上拖 | 窗位升高 → 画面变暗 |

灵敏度标定：**拖满整个视口宽度 ≈ 窗宽变化 2 倍**；窗位按数据实际跨度（p1–p99）换算，不同图手感一致。`Ctrl+R` 回到文件默认窗。

> 早期实现踩过两个坑：① 拿"上一帧结果"继续乘增量，每小步被重复放大，手感一顿一顿；② 系数取 `*2.0` 配归一化 1.0，拖 60px 就把窗宽从 400 撑到 5000（12 倍）。现在改为**基于拖拽起点累加**，`tests/test_features.py` 断言"拖 60px 不应超过 2 倍"。

---

## 色彩管理（ICC）

菜单 **视图 → 色彩管理 (ICC)**，`Ctrl+I` 开关，默认开启。

不做色彩管理时，sRGB 的图在广色域显示器上会**明显过饱和**（红色发荧光、肤色发橙）——文件里的 RGB 数值本身没有绝对含义，要配合 ICC 才知道"这个 255,0,0 是哪种红"。

链路：读取嵌入 ICC → `QColorSpace.fromIccProfile()` 解析 → `QImage.convertToColorSpace()` 转到显示器空间。取不到显示器配置就退回 sRGB。

> **两个坑**：
> 1. **PySide6 的 `convertToColorSpace()` 是原地修改、返回 `None`** —— C++ 签名返回 QImage，但绑定改成了 void 语义。直接拿返回值会 `AttributeError: 'NoneType'`，必须 `copy()` 后再转。
> 2. **Windows 的 `spool\drivers\color` 目录混着打印机配置**。误把 `CN_IJPrinter_Profile2015.icc` 当显示目标，整幅图会发灰发绿。现在按 ICC 头偏移 12 的 device class（`prtr`/`scnr`）加文件名双重排除，只认 `mntr`。

---

## 大图保护

超过阈值的图按 `1`（1:1）会**拒绝全量解码**并说明原因，而不是把机器拖进交换区。

| 阈值 | 默认值 | 依据 |
|---|---|---|
| 单边像素 | 16384 | 部分显卡纹理上限，超了不是降速而是**直接失败** |
| 总像素 | 6000 万 | 实测 10000² 的 16bit 图全量显示 **+361MB / 1.25 秒** |

都能在 `%APPDATA%\Lumen\settings.json` 里改：`max_side_pixels` / `max_full_pixels`。拒绝后仍可正常浏览，只是不做逐像素放大。

---

## 缓存

缩略图与元数据走 SQLite 磁盘缓存（`%LOCALAPPDATA%\Lumen\cache\index.db`）。

**为什么缓存缩略图而不是元数据** —— 实测同一批 3072² DR 图：

| 项 | 单张成本 |
|---|---:|
| 元数据（pydicom 读头） | 1.6 ms |
| **缩略图（读像素+降采样+套窗）** | **38.2 ms** |

缩略图是元数据的 **24 倍**成本。缓存后整目录打开：

```
首次（写缓存）  1003 ms
二次（命中缓存）   96 ms      → 提速 10.5 倍
```

缓存键是 `路径 + mtime + size`，文件被覆盖自动失效。存 JSON 而非 pickle —— pickle 反序列化任意文件不安全，而这个库要读用户传进来的目录。

### 缩略图在后台线程生成

冷缓存下每张缩略图要 21ms（3072² 的 DICOM），几百张图的目录**要卡几秒**。所以缩略图生成放在 `QThreadPool` 里跑：

- **worker 线程只做纯计算**（numpy 解码 + SQLite 读写），**不碰任何 QWidget/QPixmap**；
- 所有 Qt 对象操作（`QPixmap` / `setIcon`）**只在 GUI 线程**；
- **generation 序号**防止把上一个目录的缩略图贴到新列表上；
- SQLite **每线程独立连接**（见下）。

实测（冷缓存，20 张 3072² DICOM）：

| 指标 | 改造前 | 改造后 |
|---|---:|---:|
| GUI 线程单次事件处理 p95 | 阻塞整个生成期 | **11.1 ms**（< 16ms 帧预算） |
| 缩略图工作线程数 | 0（UI 线程） | 4 |

> **SQLite 必须每线程独立连接**。原来是全局单连接 + `check_same_thread=False`，看起来能跨线程用，但连接内部有事务状态，跨线程共享在 WAL 模式下会偶发 `database is locked`。现在按 `threading.get_ident()` 分连接。

`tests/test_thumbnail_worker.py` 锁住这几条：worker 不碰 Qt 对象、QPixmap 只在 GUI 线程创建、generation 防过期覆盖、每线程独立连接、并发读写无错、GUI 不被阻塞。

---

## 安装与运行

```powershell
cd E:\JAVA\workspace\Lumen
python -m pip install -e .
python run.py                  # 或 python -m lumen
python run.py samples\dcm\ct_series_60.dcm
```

核心依赖已内置全部解码器，安装即生效，打包版随 exe 分发（CI 与本地产物一致），用户无需 pip：

- `pylibjpeg` / `pylibjpeg-libjpeg` / `pylibjpeg-openjpeg`：压缩 DICOM（JPEG Baseline & Lossless / JPEG-LS / JPEG2000 / RLE）
- `rawpy`：相机 RAW 像素解码
- `pillow-heif`：HEIC / HEIF

可选依赖（按需装，装了自动生效，不用改代码）：

```powershell
python -m pip install pillow-avif-plugin         # AVIF
```

---

## 目录结构

```
E:\JAVA\workspace\Lumen\
├─ lumen\
│  ├─ __init__.py        # 版本 + OpenBLAS 线程压制（必须在 import numpy 前）
│  ├─ _version.py        # 版本号唯一来源（CI 从这里读）
│  ├─ app.py             # 入口：QApplication / 主题 / 图标 / 异常兜底 / 命令行参数
│  ├─ config.py          # %APPDATA%\Lumen、%LOCALAPPDATA%\Lumen\cache、Settings
│  ├─ resources\         # 图标 lumen.png / .ico / .icns（tools/make_icon.py 生成）
│  ├─ core\              # ← 解码与像素层，禁止 import 任何 UI 模块
│  │  ├─ source.py       # ImageSource 抽象（read/render/thumbnail）+ ImageMeta + 间距/值域钩子
│  │  ├─ registry.py     # 扩展名 + 内容嗅探 → 解码器派发
│  │  ├─ convert.py      # 归一化 / 百分位窗 / 窗宽窗位 / LUT / 降采样 / to_qimage
│  │  ├─ raster.py       # 位图（Pillow + 可选 heif/avif + SVG）
│  │  ├─ dicom.py        # DICOM：帧寻址 + 压缩帧按帧解码 + WW/WC + MONOCHROME1 + VOI LUT
│  │  ├─ raw.py          # 相机 RAW：TIFF IFD 解析 + rawpy（demosaic/half_size 选项）
│  │  ├─ bareraw.py      # 无头 RAW：sidecar / 自动推断 / 对话框参数 / 稳健窗
│  │  ├─ colormap.py     # 伪彩色表 + DICOM VOILUTSequence 解析/应用
│  │  ├─ measure.py      # 长度/角度/矩形 ROI 统计（PixelSpacing/rescale 换算）
│  │  ├─ histogram.py    # 256 级灰度直方图计数（抽样 ≤100 万像素）
│  │  ├─ frames.py       # 多帧播放状态机 + ±32 帧有界缓存 + 预读顺序
│  │  ├─ export.py       # 批量导出引擎（位深/命名/并发，纯逻辑不依赖 Qt）
│  │  └─ errors.py       # DecoderUnavailable / UnsupportedFormat / friendly_error
│  └─ ui\                # ← 只管展示，不碰解码细节
│     ├─ main_window.py  # 三栏布局、动作、文件流转、错误兜底、播放/测量/伪彩联动
│     ├─ image_view.py   # QGraphicsView：缩放/平移/旋转/棋盘格/测量叠加层
│     ├─ file_panel.py   # 文件列表 + 惰性缩略图（每 tick 8ms 预算）
│     ├─ info_panel.py   # 文件/图像/元数据三组 + 可折叠直方图
│     ├─ histogram.py    # 直方图绘制控件
│     ├─ export_dialog.py# 批量导出对话框（后台线程 + 进度 + 可中止）
│     ├─ settings_dialog.py # 镜像列表编辑器 + RAW 解码选项
│     └─ theme.py        # 深色 QSS
├─ packaging\
│  └─ windows\
│     ├─ installer.iss        # Inno Setup 安装器脚本
│     └─ test_installer.ps1   # 本地编译安装包的自检脚本
├─ .github\workflows\
│  ├─ ci.yml             # 3 系统 × 2 Python 跑测试 + ruff
│  ├─ build.yml          # 可复用：三平台 6 种产物
│  └─ release.yml        # 定版本 → 构建 → 发 Release
├─ tools\
│  ├─ make_samples.py    # 生成全部自测样本（不依赖任何现成素材）
│  ├─ make_icon.py       # 生成 .png/.ico/.icns
│  ├─ syntax_check.py    # 语法闸门（用 compile()，见下）
│  ├─ ci_version.py      # CI 版本号解析
│  ├─ gui_probe.py       # 离屏/真机启动 → 逐文件加载 → 截图 + 记录内存耗时
│  └─ mem_probe.py       # 分阶段内存阶梯
├─ tests\                # 56 个用例：test_core / test_export / test_syntax_gate
├─ lumen.spec            # PyInstaller 配置（手写，必须入库）
├─ samples\              # 生成物，不入库
└─ LICENSE / README.md / pyproject.toml / run.py
```

---

## 自测

```powershell
python tools\make_samples.py            # 生成 15 个图像样本（含 2 个 J2K 压缩 DICOM、1 张 27Mpx 大图、2 个故意损坏的）
python tools\syntax_check.py            # 语法闸门（用 compile()，见下）
python -m pytest tests\ -q              # 400 passed
python tools\gui_probe.py --all         # 逐文件加载 + 截图到 build\shots\（13/15 OK，2 个损坏属预期）
python tools\mem_guard_probe.py jpeg_27mpx
python tools\mem_guard_probe.py jpeg_27mpx_gui
```

测试文件按主题分工：

| 文件 | 覆盖 |
|---|---|
| `test_core.py` | 解码层：位深保真、帧寻址、窗宽窗位、坏文件兜底 |
| `test_export.py` | 导出：位深拒绝、无损校验、命名策略、并发与取消 |
| `test_dicom_compressed.py` | P0-1：J2K 压缩单帧/多帧无损、按帧解码参数、缺解码器提示 |
| `test_frames.py` / `test_playback_measure_ui.py` | P0-2：播放状态机、±32 帧有界缓存、预读、暂停/调速/调窗作废；P1-1/P1-2 的 UI 联动 |
| `test_error_paths.py` | P0-3：磁盘满/占用/权限/断网/坏缓存的翻译与兜底 |
| `test_memory_guard.py` | P0-4：子进程私有提交护栏（含 27Mpx 渲染与主窗口载入） |
| `test_measure.py` / `test_colormap.py` / `test_histogram.py` / `test_raw_options.py` | P1-1 ~ P1-4 的纯逻辑与控件测试 |
| `test_syntax_gate.py` | 语法闸门本身（防止有人改回 `py_compile`） |

> **语法闸门为什么必须用 `compile()`**：实测同一份「`import` 之后写
> `from __future__`」的代码，`ast.parse` 放行、`py_compile` 放行、
> 只有 `compile()` 报错。PEP 236 这条规则在字节码生成阶段才检查。
> 上次 `raw.py` 就是被这样放过去的——PyInstaller 只给一条 WARNING，
> 程序照常打包，运行时才让相机 RAW 静默失效。

`make_samples.py` 生成的样本覆盖：3000×2000 JPEG、1500×1000 PNG、RGBA PNG、16bit TIFF、WebP、BMP、GIF、单帧/60 帧 DICOM、12bit 裸 RAW + sidecar，以及两个坏文件用来验证错误兜底不炸窗口。

---

## 已知取舍

- **不做非破坏编辑之外的写入。** 调整（亮度/对比度/WW-WC/伪彩）只在内存里，导出另存。
- **`QPixmap.hasAlphaChannel()` 在 Windows 上不可靠。** 3 通道图经 `fromImage()` 常被转成 ARGB32，于是所有照片都"有 alpha"。棋盘格开关必须按**源数组**判断（`convert.has_transparency()`），否则不透明图也会铺格子。
- **不用 `fitInView()`。** 在 `QStackedLayout` + `QSplitter` 宿主里它算出的比例只按高度约束（800×600 图进 772×734 视口得到 1.22 而非 0.96），因此 `ImageView._apply_fit()` 自己按视口尺寸算。
- **`mapToScene()` 在 PySide6 里没有 `QPointF` 重载。** 滚轮缩放的锚点必须先取整成 `QPoint`，否则滚一下就 TypeError。
- **16bit 窗口走查表而不是 float32。** `arr.astype(np.float32)` 会把 18MB 变成 37MB 再做浮点运算；`window_int()` 用 65536 项 LUT + 一次 gather，3072² 图从 28ms 降到 10ms（降采样后 4ms）。
- **降采样用切片步长而不是花式索引。** `arr[::sy, ::sx]` 比 `linspace` 生成的坐标数组快 7 倍（7.7ms → 1.1ms），观感无差别。
- **单帧 DICOM 也走 seek 快路径。** 20 张 3072² 的目录，每张全量 `dcmread` 19ms、seek 8ms，缩略图批量生成时差距被放大。
- **小图在适应模式下不放大**，保持 1:1 居中，避免 100×100 图标被拉成满屏马赛克。
- **叠加提示层（欢迎页/错误页）必须 `setCurrentWidget` 切到前台。** `QStackedLayout(StackAll)` 里只 `show()` 不够——`ImageView.drawBackground()` 会画满不透明底色，把提示文字盖掉。
- **测量叠加层顶点存源图像素坐标，不存视口/场景坐标。** 窗口缩放、换解码宽度、旋转 90° 后依然贴合；标签/把手/圆弧在视口坐标按固定像素画（cosmetic），否则放大会变成粗线糊脸。
- **播放预读是有界的。** ±32 帧窗口 + 192MB 字节上限，窗口外的迟到结果直接丢弃；预读用**独立的 ImageSource 实例**跑在单线程池里，不碰 GUI 线程的 `_cache`。
- **伪彩/VOI LUT 只影响显示。** 导出始终按原始灰度/窗语义写文件；直方图统计当前显示数组（≤100 万像素抽样，纵轴 `log1p`）。
- **ROI 统计读取全分辨率原图有上限。** 超过 `max_full_pixels` 时改读 1024px 宽降采样原始值并按 `source_scale` 折算面积，绝不为了一个 ROI 把 1 亿像素全量读进内存。
- **压缩 DICOM 多帧必须按帧解码。** 走 `pydicom.pixels.pixel_array(path, index=i)`；`ds.pixel_array` 会把整序列一次解出（60 帧 ×512² ×16bit ≈ +100MB）。

## 真实场景实测（20 张 3072×3072 DR，共 360MB）

| 操作 | 耗时 |
|---|---|
| 打开文件夹（首次，含 Qt 控件冷启动） | 600 ms |
| 打开文件夹（二次） | 74 ms |
| 生成 20 张缩略图 | 285 ms |
| 单张切换 | 60 ms |
| 单张缩略图渲染 | 0.1 ms |
| 1:1 全分辨率切换 | 44 ms |

内存：空窗 135 MB → 打开该目录 202 MB（含 20 张缩略图 + 主视图）。切 1:1 到 3072² 全分辨率再回适应会重新降采样释放纹理。

---

## 下一阶段

路线图与优先级统一维护在 **[doc/development-plan.md](doc/development-plan.md)**（那边有状态、验收标准和排期，避免这里和实际脱节）。

**P0 与 P1 已在 2026-12-16 全部完成**（压缩 DICOM 内置解码、多帧播放与预读、异常兜底、27Mpx 内存护栏、测量工具、VOI LUT/伪彩、RAW 解码选项、直方图面板）。下一阶段（P2）优先级：

- **P2-1**：mipmap 金字塔（大图连续缩放避免反复重解）
- **P2-2**：十万张目录（虚拟列表 + 后台索引）
- **P2-3**：文件关联增强
- **P2-4**：完整设置界面（棋盘格、托盘、缓存上限等全部可改）

改代码前请先读 **[doc/notes.md](doc/notes.md)**——每个坑都对应一次真实故障；本轮新增的坑见第 10 章。
