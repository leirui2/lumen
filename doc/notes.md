# 注意事项（踩坑总表）

> 这份文档里**每一条都对应一次真实故障**，不是"最佳实践"摘抄。数字都是本机实测。
> 改代码前扫一遍对应章节；改完如果踩了新坑，补进来——不写等于没修，下一个人会再踩一次。

**图例**：🔴 会导致错误结果或崩溃 · 🟡 会导致性能/体验明显退化 · ⚪ 只是反直觉

---

## 0. 动手前的三条铁律

1. 🔴 **UI 层永远不许拿整图。** 任何"先 `read()` 全图再缩放"的写法，在 3072² 的图上是 +36MB、在 1 亿像素上是 +400MB。所有路径必须走 `read(index, target_w=...)`。
2. 🔴 **16bit 不许转 float32。** `astype(np.float32)` 让 18MB 变 37MB，再做浮点运算峰值翻倍。用 `convert.window_int()` 的 65536 项 LUT + 一次 gather（3072² 从 28ms → 10ms，降采样后 4ms）。
3. 🔴 **别动 `lumen/__init__.py` 顶部的环境变量块。** 它在 `import numpy` 之前把 `OPENBLAS_NUM_THREADS` 等 5 个变量压成 1，是私有提交从 421MB 降到 68MB 的唯一原因（见 §1.1）。顺序错了（放到 `import numpy` 之后）就完全无效。

---

## 1. 内存与解码

### 1.1 🔴 OpenBLAS 按逻辑核预留工作区，白吃 354MB

| | 工作集 | 私有提交 |
|---|---:|---:|
| python 启动 | 13.6 MB | 6.2 MB |
| `import numpy` | 26.6 MB | **370.7 MB** |
| 压线程数后再 import | 25.6 MB | **16.7 MB** |

**根因**：numpy 自带的 OpenBLAS 会按 `nproc`（本机 16 逻辑核）预留每线程工作区。**看图全程一次 BLAS 都不调用**，纯浪费。

**修法**：`lumen/__init__.py` 最顶部、`import numpy` 之前：

```python
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
           "NUMEXPR_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
    os.environ.setdefault(_v, "1")
```

用 `setdefault` 而不是直接赋值，留出用户覆盖的余地。

**后果**：整机私有提交 421.2MB → 68.1MB。这条如果被"优化"掉，程序会看起来莫名其妙吃 400MB。

### 1.2 ⚪ 工作集里有约 60MB 是 Qt 共享 DLL 的只读页

任务管理器看 WS 会偏大（空窗 132MB），但其中约 60MB 是 `Qt6Core.dll` 等跨进程共享的只读页，**不占实际物理内存增量**。判断泄漏要看**私有提交**（`PrivateUsage`，约 68MB）。

### 1.3 🔴 `QPixmap.hasAlphaChannel()` 在 Windows 上对不透明图也返回 True

**现象**：所有不透明照片都铺上了透明棋盘格。

**根因**：`QImage` 从 3 通道 `np.asarray` 构造时，`QPixmap.fromImage()` 会把它转成 ARGB32，alpha 全 255，但 `hasAlphaChannel()` 只看格式不看内容，于是返回 True。

**修法**：按**源数组**判断——`convert.has_transparency(arr)`（抽样检查 alpha 通道是否有 <255 的像素）。`ImageView.set_checkerboard()` 只在真透明时才画格子。

### 1.4 ⚪ 全图 `QPixmap` 会走 GPU 纹理，且可能超硬件上限

27Mpx 的 ARGB32 全图 `QPixmap` 是 **103MB** 显存/纹理，且部分老显卡 `GL_MAX_TEXTURE_SIZE` 只有 16384——边长超了会直接显示空白。
所以显示层用 `QImage` + `QPainter` 分块绘制，不用全图 `QPixmap`。

### 1.5 ⚪ 1:1 之后必须重新降采样才能释放纹理

用户从 1:1 退回"适应窗口"时，如果只是改 transform，全分辨率纹理仍驻留（实测 182.4MB）。正确做法是重新按视口宽度解码一次（→145.4MB）。

---

## 2. Qt / PySide6

### 2.1 🔴 `fitInView()` 在 QSplitter + QStackedLayout 宿主里只按高度算

**现象**：800×600 的图放进 772×734 的视口，`fitInView(item, KeepAspectRatio)` 得到 **1.2228**（=734/600），而正确值应是 **0.96**（=770/800）。反推 Qt 内部用的是 978×734 的视口——比 `viewport().size()` 报的宽 206px。

**为什么难查**：把 `ImageView` 单独 `show(772, 734)` 时一切正常（0.96）；逐个加 QSS、背景、updateMode、滚动条策略、拖拽、anchor、alignment、NoFrame，全部保持 0.9575–0.9600。**只有放进最终的 QSplitter + QStackedLayout 组合里才复现。**

**修法**：**不要用 `fitInView`。** `ImageView._apply_fit()` 自己算：

```python
s = min((vp.width() - 2) / iw, (vp.height() - 2) / ih)
s = min(s, 1.0)          # 小图不放大
self.setTransform(QTransform().scale(s, s))
self.centerOn(self._item)
```

旋转 90/270 时用交换后的 `iw/ih`；留 2px 余量避免边缘恰好触发滚动条。

### 2.2 🔴 `mapToScene()` 在 PySide6 里没有 `QPointF` 重载

**现象**：滚轮一滚就崩：

```
TypeError: 'PySide6.QtWidgets.QGraphicsView.mapToScene' called with wrong argument types:
  QGraphicsView.mapToScene(QPointF)
Supported signatures: ... mapToScene(QPoint) / mapToScene(QPolygon) / ...
```

**修法**：`event.position()` 返回 `QPointF`，先 `QPoint(int(round(x)), int(round(y)))` 再传。
凡是把 `QPointF` 喂给老 API 的地方都要检查一遍。

### 2.3 🔴 `QStackedLayout(StackAll)` 里提示层会被不透明背景盖住

**现象**：欢迎页/错误页的 `QLabel` 明明 `show()` 了，却看不见。

**根因**：`StackAll` 模式所有层都可见，但层叠顺序按添加顺序。后添加的 `ImageView.drawBackground()` 会 `fillRect` 满不透明底色，把下面的提示层盖掉。

**修法**：`setCurrentWidget(self._hint)` + `raise_()`，用 `setCurrentWidget` 而不是 `show()`。

### 2.4 🟡 QSS 三个坑（导出对话框曾整个白底黑字）

1. **没定义就退回系统默认**：`theme.py` 原来只写了 `QMainWindow/QWidget/QTreeWidget/...`，导出对话框用了 `QComboBox/QLineEdit/QSpinBox/QPushButton/QGroupBox/QCheckBox/QRadioButton/QProgressBar`，全部白底黑字。
2. **下拉弹层是独立顶层窗口**：`QComboBox` 的 popup 是 `QAbstractItemView` 的独立窗口，父级选择器管不到，必须单独写 `QComboBox QAbstractItemView { ... }`，否则展开一列白底白字。
3. **`url()` 的基准是进程工作目录，不是样式表文件目录**：写成相对路径时，从别的目录启动就找不到图标。`theme.py` 在导入时用 `Path(__file__).parent` 解析成绝对路径。
4. ⚪ **border 三角在 Fusion 风格下不渲染**：`border-left: 4px solid transparent` 那套 CSS 三角技巧在 Qt 的 Fusion 里不出来，改成 PNG 图标资源。

### 2.5 🔴 `convertToColorSpace()` 原地修改并返回 `None`

PySide6 的 `QImage.convertToColorSpace()` 是**原地修改**，返回值是 `None`。写成 `img = img.convertToColorSpace(cs)` 会得到 `None`，后续 `img.width()` 直接崩。
必须先 `copy()` 再调，或者调用后继续用原对象。

### 2.6 🟡 系统 ICC 目录里混着打印机配置文件

**现象**：开启色彩管理后，整图发灰发绿。

**根因**：`QColorSpace` 遍历 `C:\Windows\System32\spool\drivers\color` 时选中了 `CN_IJPrinter_Profile2015.icc`——打印机配置文件不是显示器配置文件。

**修法**：读 ICC 头偏移 12 的 device class，排除 `prtr`（printer）与 `scnr`（scanner），只接受 `mntr`（monitor）/`scnr` 之外的显示类。

### 2.7 ⚪ `QApplication.setWindowIcon()` 不会自动继承到 `QMainWindow`

**现象**：任务栏和托盘是空白方块，用户以为程序没启动。

**修法**：`MainWindow.__init__` 里显式 `self.setWindowIcon(make_icon())`。测试断言图标必须**同时**含 ≤32（任务栏/托盘）和 ≥48（Alt-Tab）尺寸。

### 2.8 ⚪ QSS 里 `font-weight: bold` 对 `QLabel` 生效但对 `QTreeWidget` 的 item 需要 `QTreeWidget::item`

细节，但调信息栏时踩过：给 `QTreeWidget` 设置 `font-weight` 没用，要写 `QTreeWidget::item { font-weight: 600; }`。

---

## 3. 图像算法

### 3.1 🔴 降采样"先切后裁"= 只保留左上角（最严重的一次事故）

```python
sy = max(1, h // new_h)     # 3072 → 1553 时 = 1
sx = max(1, w // new_w)
out = arr[::sy, ::sx]       # 步长为 1，根本没缩小
out = out[:new_h, :new_w]   # 裁掉的是右下角
```

**只要目标宽 > 原图一半，输出就退化成"原图左上角的直接复制"。**

**现场表现极具迷惑性**：左侧缩略图完全正常（缩得狠，步长 ≥2，恰好绕过），但主视图按窗口宽解码（约原图 50%）时，大图只有左上角。用户报"图片显示不全"，第一反应会怀疑布局或滚动条，其实在解码层。

**修法**：按缩放比例分两条路径。

| 场景 | 做法 | 3072² → |
|---|---|---:|
| 缩得狠（目标 ≤ 原宽 1/3） | 整数步长切片 `arr[::sy, ::sx]` | 0.4 ms（→300） |
| 缩得浅（目标 > 原宽 1/3） | **整数盒平均** `reshape + mean(axis=(1,3))` | 19 ms（→1553） |

**盒平均不要用 `np.add.reduceat`**：同尺寸 **275ms**（逐切片串行），`reshape + mean` **19ms**，快 14 倍。

**锁定**：`tests/test_downsample.py` 30 用例——四象限可辨识合成图 + 穷举 `target_w`（含非正方形、uint8、RGB、dtype 保真）。**任何"先切后裁"的实现都会被立刻抓住。**

### 3.2 🔴 窗宽窗位的量纲错位 → CT 全黑

**现象**：CT 图打开全黑，`std = 0.0`。

**根因**：自动窗用**原始像素值**统计（p1..p99），`render()` 却先套 `rescale slope/intercept`（CT 是 −1024 偏移）再查窗。两个空间对不上，窗完全套错。

**修法**：`dicom._rescaled()` 把所有统计统一到 HU 空间后再算窗。

### 3.3 🟡 DICOM 标签里的窗宽窗位可能是坏的，必须校验

真实工业 DR 图：标签 `WindowCenter=33497 / WindowWidth=60043`，而实际 p1..p99 是 `4251..11442`——按标签套窗，利用率只有 12%，整图压成十几级灰阶，一片黑。

**修法**：`_try_tag_window()` 只做一条判断——**动态范围利用率 ≥ 50%**。

**千万不要**写成"落在窗内的像素 ≥ 90% 才接受"。脑窗（WC=40 / WW=400）只框脑组织、四周全是黑的，落窗比例很低但**完全合法**，加了这条会把正确的脑窗判成坏窗。

### 3.4 🔴 16bit 导出不许套窗

窗宽窗位是**显示语义**。16bit PNG/TIFF 写的是**原始像素值**（给归档、二次分析、别的软件重新调窗用）。把窗映射写进 16bit 文件 = 破坏性修改，原始灰度信息永久丢失。
8bit 导出才套窗（"所见即所得"）。

### 3.5 ⚪ 16bit RGB 必须转灰度再写

PNG/TIFF 的 16bit 只有灰度能保证逐像素无损；16bit RGB 会被 Pillow 拒绝或静默降级。导出前判断 `arr.ndim == 3 and dtype == uint16` → 转灰度。

### 3.6 ⚪ 扩展名别名要归一

`jpeg → jpg`、`tiff → tif`。不归一的话导出对话框选 "JPEG" 得到的文件名后缀是 `.jpeg`，而后续 `on_exists` 判断按 `.jpg` 找，永远找不到同名文件，静默覆盖。

### 3.7 🔴 `QLabel.setPixmap()` 不会缩放超尺寸的图

**症状**：抠图预览只显示图片的**左上角**，而且完全不能缩放/平移。

**根因**：`QLabel` 把 pixmap 按**原始像素**画进自己的矩形，超出部分直接被裁掉。
它没有缩放能力（`setScaledContents` 有，但拉伸变形且无交互）。

**修法**：用 `QGraphicsView`（Lumen 主视图的 `ImageView` 直接复用）——
滚轮缩放、拖拽平移、适应窗口全都现成。

> **教训**：凡是"显示一张可能比控件大的图"，都不能用 `QLabel`。
> `QLabel` 适合放图标/小图，不适合做图片查看器。

### 3.8 🔴 撤销栈必须存「修改前」的像素

**症状**：撤销按钮点了没反应，撤销后像素还是修改后的值。

**根因**：在"掩码已被修改"的信号槽里取区域副本 —— 那是**修改后**的值。
撤销时把它写回去，等于又写了一遍修改后的内容。

**修法**：修改**前**就把快照发出去：

```python
# 视图里
before = region.copy()          # 修改前
region[disk] = val              # 修改
self.beforePatch.emit(rect, before)   # 把"修改前"发出去
```

> 通用教训：**任何"记录历史以便撤销"的逻辑，快照必须在写入之前取**。
> 在写入之后取到的是新值。

### 3.9 🔴 `mapToScene` 在 PySide6 里没有 QPointF 重载

Lumen 的第 2 次踩这个坑（第一次在主视图的滚轮缩放）。

```python
self.mapToScene(event.position())     # ❌ TypeError
```

PySide6 只提供 `mapToScene(QPoint)` / `(QRect)` / `(QPolygon)` / `(QPainterPath)`。
`event.position()` 返回 `QPointF`，必须先取整：

```python
p = QPoint(int(round(pos.x())), int(round(pos.y())))
scene = self.mapToScene(p)
```

> **教训**：Qt 的 C++ API 有隐式 `QPointF → QPoint` 转换，PySide6 **没有**。
> 凡是 C++ 里能直接传的类型，PySide6 里都要先显式转换。

### 3.10 🔴 流式处理必须传「工厂」而不是生成器

**症状**：`build_alpha_streaming(src.read_bands(512), opts)` 报
`ValueError: not enough values to unpack (expected 3, got 2)`。

**根因**：第一版实现把生成器产出的**所有行带都存进 `edge_rows`**，
等于整图驻留 —— 流式就白做了。而且背景色要从**边框**估，
边框（下边界）在流的末尾，所以必须扫两遍；生成器只能消费一次。

**修法**：参数改成 `band_factory`（可调用对象），每次调用重开一次流：

```python
build_alpha_streaming(lambda: src.read_bands(512), opts)
```

`tests/test_streaming_cutout.py::test_streaming_consumes_stream_twice`
断言 `factory()` 被调用**恰好 2 次**；
`test_streaming_does_not_hold_all_bands` 断言源码里不再有 `edge_rows`。

### 3.11 🔴 TiledMask 不是 ndarray：`alpha == 0` 恒为 False

**症状**：6000² 走流式后，信息栏显示「透明 **0.0%**」，
但实际去掉的像素是 3200 万。

**根因**：`_update_info` 里写的是 `np.count_nonzero(alpha == 0)`。
`TiledMask` 没有实现 `__eq__`，`alpha == 0` 退化成**对象比较**返回 `False`，
`count_nonzero(False)` = 0。

**修法**：按能力分派 —— 有 `count_zero()` 就走它：

```python
if hasattr(alpha, "count_zero"):
    transparent = int(alpha.count_zero())
else:
    transparent = int(np.count_nonzero(alpha == 0))
```

> **教训**：鸭子类型对象（`TiledMask` 冒充 ndarray）不能直接套 ndarray 的
> 表达式。凡是"看起来像数组但不是"的对象，都要显式检查能力。

### 3.12 🔴 降采样索引在同一 tile 内不连续

**症状**：`_read_tiled_preview` 报
`could not broadcast input array from shape (1021,) into shape (239,)`。

**根因**：预览的列索引 `xi` 是**等距采样**（`0, 3, 6, 9, ...`），
同一 tile 内的索引不连续。第一版按 `[c0:c1]` 切连续区间，切出来 1021 个
元素，而目标只有 239 个。

**修法**：按**索引数组**取，不按区间切：

```python
out[i, k:k2] = tile[row_in_tile, col_in[k:k2]]   # col_in 是取模后的索引数组
```

### 3.13 🔴 判断"是否大图"要用源文件尺寸，不能用传入的数组

**症状**：6000² 的图传进抠图对话框，仍然走普通路径（掩码是 ndarray 不是
TiledMask），内存照样爆。

**根因**：主窗口为了省内存，传进来的 `rgb` 是**降采样后的 1400²**。
`_build_mask` 用 `self._src.shape` 判断像素数，永远只有 196 万，
永远达不到 1200 万的阈值。

**修法**：优先用 `self._source.meta.width/height`（源文件真实尺寸）：

```python
if self._source is not None:
    m = getattr(self._source, "meta", None)
    if m is not None and m.width and m.height:
        h, w = int(m.height), int(m.width)
```

> **教训**：凡是"按尺寸决定策略"的逻辑，判断依据必须是**原始尺寸**，
> 不是为了省内存而降采样后的那份。

### 3.14 🔴 Inno Setup 的 [Run] 不能直接跑协议 URI

**症状**：装完弹
`Setup / Unable to execute file: / ms-settings:defaultapps / CreateProcess failed; code 2 / 系统找不到指定的文件。`

**根因**：Inno Setup 的 `[Run]` 段用 **CreateProcess** 启动条目，
而 CreateProcess **只认文件路径**，不认协议 URI。
`ms-settings:` 是协议，必须由 **ShellExecute** 解析。

实测三种方式（同一台机）：

| 方式 | 结果 |
|---|---|
| `subprocess.Popen(["ms-settings:defaultapps"])` | ❌ winerror=2「系统找不到指定的文件」 |
| `explorer.exe ms-settings:defaultapps` | ✅ pid 起来了 |
| `os.startfile("ms-settings:defaultapps")` | ✅ OK |

**修法（最终版）**：给 `[Run]` 加 **`shellexec`** 标志，让 Inno Setup 自己走
ShellExecute，直接把协议 URI 交给系统解析。不依赖 explorer.exe 的路径，也不受
CreateProcess 限制。

```ini
[Run]
Filename: "ms-settings:defaultapps"; \
  Description: "去「默认应用」把 Lumen 设为默认看图程序"; \
  Flags: postinstall skipifsilent shellexec nowait
```

**⚠️ 中间踩过的第二个坑（0.1.2 就死在这里）**：第一版修法是
`Filename: "{sys}\explorer.exe"; Parameters: "ms-settings:defaultapps"`。
`{sys}` = `C:\Windows\system32`，但 **explorer.exe 不在那里**：

| 路径 | 存在 |
|---|---|
| `C:\Windows\explorer.exe` | ✅ |
| `C:\Windows\system32\explorer.exe` | ❌ **不存在** |
| `C:\Windows\SysWOW64\explorer.exe` | ✅ |

于是报错只是换了文件名：
`Unable to execute file: C:\Windows\system32\explorer.exe / CreateProcess failed; code 2.`
要包 explorer.exe 的话必须用 `{win}`，不是 `{sys}`。但既然 `shellexec` 可用，
就别绕 explorer 了。

> 同类陷阱：`http://`、`mailto:`、`file:` 等一切协议 URI 在 `[Run]` 里
> 要么加 `shellexec`，要么包一层 explorer.exe / `cmd /c start "" URI`。

`lumen/core/assoc.py` 的 `open_default_apps()` 也同步加了 explorer 兜底
（原来失败时的回退是 `shell:AppsFolder\...DefaultExperienceHost`，
那个路径在新版 Windows 上已经不存在了）。

**怎么验证的**（别靠"看起来对"）：
1. `Flags` 里塞一个假标志 `bogusflagxyz` → ISCC 报
   `Parameter "Flags" includes an unknown flag.` ⇒ 证明 `shellexec` 是真标志，
   不是被静默忽略的拼写错误。
2. 编译一个只有该 `[Run]` 条目的最小安装包，`/SILENT /LOG=` 装一遍，
   日志里出现 `Type: ShellExec` + `Filename: ms-settings:defaultapps`，无报错。
3. **对照组**：去掉 `shellexec` 再装一遍，日志里就是用户那张截图上的
   `CreateProcess failed; code 2.` ⇒ 完整复现了故障，说明修的是真因。

锁定测试：`tests/test_assoc.py`
- `test_no_bare_ms_settings_exec` —— 源码里不许 `Popen(["ms-settings:...`
- `test_open_default_apps_falls_back_to_explorer` —— 兜底必须是 explorer.exe
- `test_installer_run_entry_uses_shellexec` —— `[Run]` 里凡出现 `ms-settings:`
  的行必须带 `shellexec`；且禁止 `{sys}\explorer.exe`（那个路径不存在）

### 3.15 🔴 预览的 RGB 与 alpha 必须用同一套采样索引

**症状**：用户打开 1280×1706 的 JPEG 抠图，画面是"原图左上角被放大"，
腿被切掉、身上出现奇怪的透明斑，看起来像"扣乱了"。

**根因**：`_rebuild_preview` 里 RGB 和 alpha 用了两种索引：

```python
# RGB —— 只是"取前 ph 行"，等于左上角裁剪
yi = np.arange(ph)
# alpha —— /scale 铺满整张图
yi = np.arange(ph) / scale
```

两者输出都是 `(ph, pw)`，所以**不报错**，只是内容错位：

```
1280×1706 源图，scale=0.8206，预览 1050×1400
RGB   取 [0..1399] × [0..1049]   ← 左上角裁剪
alpha 取 [0..1704] × [0..1278]   ← 全图缩放
```

用同一份 alpha 分别按两种采样合成，BAD 那张与用户截图逐点一致。

**修法**：RGB 也按 `/scale` 取，并 `np.clip` 到边界。

> **教训**：凡是"两路数据要叠在一起显示"，采样索引必须**同一套**。
> 形状一致不代表对齐 —— numpy 不会替你检查，只会安静地串画面。
> 测试也必须用**非正方形 + 需要降采样**的图；正方形小图（600²/3000²）
> scale=1 或行列同比例，恰好踩不到这个 bug。

### 3.16 自动抠图算错了要有退路

用户报"无法返回原图"：自动抠图一旦算错，唯一退路是关掉窗口重开。

`MaskEditorView.set_all(255)` + 工具栏「还原原图 (R)」把整张掩码刷回不透明；
操作本身压进撤销栈，按错了能撤销回来。

### 3.17 `_notify` 只被调用、从未定义

`_on_auto_changed` 一直在调 `self._notify(...)`，但这个方法从来没写。
只要有过手工修边，改一次容差就 `AttributeError`。

补上之后还有一个顺序坑：原来先 `_notify` 再 `_recompute`，
而 `_recompute` 会调 `_update_info` 覆盖信息栏 —— 提示被立刻冲掉。
必须**先重算、后提示**。

---

## 4. DICOM

### 4.1 ⚪ 多帧 seek 偏移的算法

```
off = file_size - frames * rows * cols * bytes_per_sample * samples_per_pixel
```

要求 `off >= 132`（128 字节前导 + "DICM"）。算出来小于 132 说明不是"文件尾连续存放"的布局（有额外头/尾），退回 `dcmread` 全读。

### 4.2 🔴 压缩语法先报缺依赖，不要硬解

`TransferSyntaxUID` 不是 `1.2.840.10008.1.2` / `.1` / `.2` 时，`ds.pixel_array` 会抛 `RuntimeError`。必须先判断并抛 `DecoderUnavailable`，提示 `pip install pylibjpeg pylibjpeg-openjpeg pylibjpeg-libjpeg`，而不是让用户看一堆堆栈。

> **已解决（P0-1）**：pylibjpeg 三包（`pylibjpeg` / `pylibjpeg-libjpeg` / `pylibjpeg-openjpeg`）
> 已升为核心依赖并随打包版分发；压缩多帧走 `pydicom.pixels.pixel_array(path, index=i)` 按帧解码；
> 缺解码器时仍给出可读的安装提示。详见 §9.1 / §9.2。

### 4.3 ⚪ 中文机构名会报警告

不设 `ds.SpecificCharacterSet = "ISO_IR 192"` 时，写中文 `InstitutionName` 会报：
`UserWarning: Failed to encode value with encodings: iso8859`。读没事，写/合成样本时要设。

### 4.4 ⚪ `WindowCenter` 可能是 MultiValue 或字符串 `"40\400"`

`_first()` 要同时处理 `MultiValue` 和反斜杠分隔的字符串，否则拿到的是 `"40\\400"`，`float()` 直接炸。

---

## 5. 打包与 CI

### 5.1 🔴 workflow 顶层 `name` 不能引用 `matrix` 上下文

```yaml
name: Build ${{ matrix.os }}      # ❌ 整个文件校验失败
```

表现为 run 里 **jobs = 0**，连报错都没有，只显示 "No jobs were run"。`name` 里只能用 `github.*` / `inputs.*` / `vars.*`。

### 5.2 🔴 别把 Python 代码塞进 bash heredoc

```bash
VERSION=$(python - <<'EOF'
${{ inputs.version }}     # 引号被吃掉，输入变成裸文本
EOF
)
```

GitHub Actions 会先做表达式替换再交给 shell，heredoc 的引号语义被破坏。
**修法**：版本解析独立成 `tools/ci_version.py`，workflow 只调 `python tools/ci_version.py --version`。

### 5.3 ⚪ Linux 上跑 Qt 必须 offscreen + xcb 依赖

```yaml
env:
  QT_QPA_PLATFORM: offscreen
run: sudo apt-get install -y libxcb-cursor0 libxkbcommon-x11-0 libegl1 libgl1
```

不装 `libxcb-cursor0` 时 Qt 6.5+ 启动直接报 `could not load the Qt platform plugin "xcb"`。

### 5.4 🔴 release 工作流不能开 `cancel-in-progress: true`

macOS runner 排队最久，每次新 run 一来就被取消，导致 macOS job 永远跑不完。release 必须 `cancel-in-progress: false`。

### 5.5 ⚪ Inno Setup 三处路径/语言坑

1. 脚本里的相对路径是**相对 `.iss` 文件所在目录**，不是工作目录 → 要写 `..\..\dist\...`。
2. `SourcePath` 是**只读的编译器变量**，不能赋值；要自己定义 `#define MySourceDir` 且必须是**绝对路径**。
3. 没有 `English.isl`，`Default.isl` 已经含中英文；写成 `Languages: ...; MessagesFile: "compiler:Languages\English.isl"` 会编译失败。

### 5.6 🔴 macOS runner 在部分账户上完全不可用

**识别特征**（一眼判断，不用等）：

- `runner_name` 为空、`steps` 为空数组
- `started_at` 与 `completed_at` **同一秒**
- 状态 `cancelled`，且 36 个 macOS job 中 0 成功

这不是代码问题，是账户/额度问题。处理方式：macOS job 标 `continue-on-error: true` 且 `experimental`，publish job 用 `if: ${{ !cancelled() }}` 保证 Windows/Linux 照常发布。

### 5.7 ⚪ PyInstaller windowed 模式没有 stdout

`--windowed` 打包后 `print()` 无处可去，`--version` 参数在控制台看不到任何输出。
**修法**：`--version` 同时把版本写到 `%APPDATA%\Lumen\version.txt`，用文件核对。

### 5.8 ⚪ 语法闸门必须用 `compile()`，不能只用 `py_compile` / `ast.parse`

两者都会漏掉一部分错误（且 `py_compile` 会顺手写 `__pycache__`）。`tools/syntax_check.py` 用 `compile(source, path, "exec")` 遍历 34 个文件，作为提交前的第一道闸。

### 5.4 🔴 无窗口子命令必须在 `QApplication` 之前处理

**症状**：`Lumen.exe --version` **永远不返回**（实测 120 秒超时）。看起来像"启动很慢"，其实是挂死。

**根因**：处理 `--version` 的代码写在 `QApplication` 创建**之后**。
打包成 windowed exe（`--windowed`，无控制台）时 `print()` 无处输出，
于是进程继续往下走、创建窗口、进入 GUI 事件循环——**永远不会退出**。

自动化脚本/CI 调 `Lumen.exe --version` 就会整个卡住。

**修法**：所有"报告信息然后退出"的子命令都挪到 `QApplication` 之前：

```python
def main(argv=None):
    argv = list(sys.argv if argv is None else argv)
    if "--version" in argv or "-V" in argv:
        ...            # 打印 + 写 version.txt + return 0
    if "--register-associations" in argv or ...:
        ...            # 注册 + 写 assoc.log + return 0
    app = QApplication(argv)     # ← 到这里才允许创建 GUI
```

**教训**：任何"打印信息然后退出"的 CLI 分支，如果放在 `QApplication` 之后，
在 windowed 模式下**必然挂死**——因为 stdout 不存在，进程不会结束。

**锁定**：`tests/test_cli.py` 断言子命令分支的行号 < `QApplication` 创建的行号，
并用 spy 断言 `--version` **不会创建 QApplication**。

### 5.5 🔴 windowed exe 的 stdout 不可见，输出要写文件

`--windowed` 打包后没有控制台，`print()` 的内容**看不到**（不是报错，是静默丢弃）。
所以凡是"给脚本看的输出"，必须同时写到文件：

- `--version` → `%APPDATA%\Lumen\version.txt`
- `--register-associations` → `%APPDATA%\Lumen\assoc.log`

---

## 6. 版本号与自动更新

### 6.1 🔴 版本号只写进了产物文件名，没写进源码

**现象**：装了最新版，关于对话框还是 `v0.1.0`。

**根因**：`build.yml` 把版本用在 `Lumen-0.1.0.17-windows-x64.zip` 这种**文件名**上，但从未改过源码里的 `_version.py`。exe 内部的版本永远是 0.1.0。

**修法**：`tools/stamp_version.py` 在打包前重写 `_version.py` 的 `VERSION` / `BUILD_NUMBER`；CI 在跑测试之前就注入。

### 6.2 🔴 `__version__ = VERSION` 丢掉构建号 → 无限提示更新

`0.1.0.17` 的 exe 里 `__version__` 是 `"0.1.0"`，比较时永远小于线上的 `0.1.0.17`，于是**每次启动都提示有新版本，装多少次都一样**。

**修法**：`__version__ = version_string()`（带 BUILD_NUMBER）。

### 6.3 🔴 `/releases/latest` 对"全是预发布版"的仓库恒 404

**现象**：检查更新永远"失败"或永远"已是最新"。

**根因**：GitHub 的 `releases/latest` **只返回非 prerelease 的最新版**。本项目 push main 发的全是 prerelease，于是这个接口 404。早期代码在列表分支返回 `None` 后继续打 latest，把"已是新版"误报成"检查失败"。

**修法**：一律拉 `/releases?per_page=30`，自己按版本号排序取最大；列表请求失败时安静返回 `None`（不报错），只有仓库确实没有版本时才抛。

### 6.4 🔴 更新安装器被运行中的 exe 占用

直接 `start installer.exe` 时主程序还占着文件，安装包会弹"文件正在使用"。

**修法**：生成 `%TEMP%\lumen_update.bat`，轮询主进程 PID 直到退出，再 `start` 安装包，最后自删。

### 6.5 🔴 「检查更新」弹框闪一下就没了 —— 三个 Qt 线程坑叠加

**症状**（用户反馈）：点「检查更新」弹个框瞬间消失，之后整个 Lumen 点不了。

**根因是三处叠加**（都实测复现过）：

| # | 写法 | 后果 |
|---|---|---|
| a | `thread.started.connect(self._worker.run)` | `run` 是普通 Python 方法**不是 Qt 槽**，`started` 信号在 **GUI 线程**被处理 → 网络请求在 GUI 线程同步跑，界面卡死 |
| b | `_stop_thread()` 里 `thread.wait(3000)` | GUI 线程在等一个**从没启动**的线程 → `QThread: wait: Thread tried to wait on itself` |
| c | `QThread` 没有 parent，`self._thread = None` 后被 GC | 线程还在跑但对象被回收 → `QThread: Destroyed while thread is still running` → **进程崩溃** |

三者的组合效果 = 弹框闪一下 + 进程崩在 Qt 的线程清理里 → 主界面卡死。

**修法**：

```python
self._thread = QThread(self)              # c: 必须有 parent
self._worker = _CheckWorker()             # 不能有 parent（已 moveToThread）
self._worker.moveToThread(self._thread)
QMetaObject.invokeMethod(self._worker, "start",
                          Qt.ConnectionType.QueuedConnection)
```

**收尾只 quit 不 wait**：

```python
def _request_quit(self):
    t = self._thread
    if t is not None:
        t.quit()          # 只请求事件循环退出，不阻塞 GUI 线程
```

对象回收交给 `thread.finished` 信号 → `_on_thread_finished` 里 `deleteLater`。

> **触发 worker 的三种写法，只有一种能用**：
> | 写法 | 结果 |
> |---|---|
> | `thread.started.connect(worker.run)` | 在 GUI 线程执行（run 不是槽） |
> | `QTimer.singleShot(0, worker.run)` | `Cannot create children for a parent that is in a different thread` |
> | `QTimer(worker)` 实例 | 同上（parent 线程归属错乱） |
> | **`QMetaObject.invokeMethod(worker, "start", QueuedConnection)`** | ✅ 正确 |

**验证**：`build/verify_update_dialog.py` —— 打包版打开对话框 → 正常显示「发现新版本 0.1.0.26」，零 Qt 警告，GUI 线程单次事件处理 2.60ms。

### 6.6 🔴 GitHub 加速镜像的 URL 格式

**多数镜像是 `前缀 + 完整原始 URL`，不是 `前缀 + 路径`。**

实测同一个 60MB 文件：

```
https://gh-proxy.com/https://github.com/...   → 正常
https://gh-proxy.com/leirui2/lumen/...        → HTTP 404
```

第一版写成了"前缀 + 路径"，结果"加速"反而让下载**全部失败**。

**设计要点**：
- 镜像只用于 **asset 下载**（大文件），API 查询仍直连（镜像对 API 支持不稳）；
- **镜像失败自动回退直连** —— 镜像是"更快的路"不是"唯一的路"；
- 每个镜像独立超时（25s），别让一个死源拖住整个更新；
- **取消是用户意图**：发请求前就查取消，且不回退到下一个源；
- 失败必须清掉 `.part` 残片。

---

## 7. 单实例

### 7.1 🔴 探测连接会被当成真实请求

用主通道探测"有没有实例"时，服务端的 `newConnection` 会把它当成一次**打开文件**的请求，白 emit 一次 `activated`（表现为点图标时窗口无谓地闪一下）。

**修法**：探测走独立的 `.probe` 后缀通道，服务端识别后直接回一个字节关闭，不触发任何信号。

### 7.2 🔴 `notify_existing()` 里不能 `waitForReadyRead()`

**现象**：通知返回成功，但对方没收到文件。

**根因**：`waitForReadyRead` 阻塞事件循环，服务端的 `newConnection` 根本没机会派发（同进程测试时必现；跨进程也可能因调度顺序失败）。

**修法**：`write` + `flush` + `waitForBytesWritten` 之后**立刻断开返回**，不等回执。

### 7.3 🟡 `readyRead` 与 `disconnected` 会各来一次

同一连接会触发两次，导致 `activated` emit 两次、窗口反复 raise 闪烁。

**修法**：用 `id(conn)` 的 `set` 去重。**不要用 Qt 动态属性**（`setProperty`）——断开的 socket 可能已被回收，对已析构对象设属性会**静默失败**，去重直接失效。

---

## 8. 测试与验证方法

### 8.1 🔴 同进程测 IPC 会产生假阴性

客户端的 `waitForConnected` / `waitForBytesWritten` 会阻塞事件循环，服务端的 `newConnection` 派发不出去。第一次测就得到"通知成功但对方收不到"的错误结论。

**结论**：互斥/唤醒类逻辑**必须起两个真进程验证**（`build/verify_single_real.py`）。单进程里只能测纯逻辑（命名、payload 过滤、路径校验）。

### 8.2 🟡 offscreen 平台没有字体，截图是豆腐块

`QT_QPA_PLATFORM=offscreen` 下所有中文变方框。**截图只能用于检查布局，不能用于验收字体**。字体与配色必须真机 `win.grab()` 目检。

### 8.3 ⚪ 修 bug 的测试必须"修复前失败"

补一个恒真断言（比如 `assert result is not None`）等于没测。降采样那次事故的测试用**四象限不同颜色的合成图**——只要实现"先切后裁"，右下角就会是纯色，断言立刻失败。

### 8.4 ⚪ `gui_probe.py` 的退出码要容忍故意损坏的样本

`samples/broken.jpg` 与 `samples/broken.dcm` 是**故意**做的坏文件，用于验证错误兜底。探针脚本要按"预期失败"处理，否则 CI 永远红。

### 8.5 ⚪ PowerShell 读 UTF-8 文件要显式指定编码

`Get-Content file.py` 在中文 Windows 上默认按 ANSI 解码，中文注释全变乱码（`鐗堟湰鍙风殑...`）。用 `Get-Content -Encoding UTF8`，或直接用 read 工具。

### 8.6 🔴 性能归因必须先排除"一次性 import 成本"

**教训**：我曾断言"`open_source` 要 597ms，元数据缓存省不了"，据此提了个
"跳过 DicomSource 构造"的优化方向。**结论是错的**。

实测拆解：

```
import pydicom                564 ms   ← 一次性，被我算进了 open_source
dcmread(stop_before_pixels)  1.2–2.2 ms
open_source（第二次起）      2.1 ms
```

**为什么错**：我在一个新进程里第一次调 `open_source`，把 `import pydicom`
的时间算进去了。Python 的 import 是惰性的——第一次引用某个模块才加载。
凡是"第一次调用特别慢、第二次就快了"的性能数据，都要先怀疑 import。

**怎么避免**：
- 测任何函数前先 warm up 一次，把 import 成本排除；
- 或在计时前后都打印 `sys.modules` 差集。

### 8.7 🔴 换一条技术路线前，先在真实数据上验证收益

本轮我为"加速 DICOM 降采样"试了三条路线，**全部实测否决**：

| 方案 | 实测 | 结论 |
|---|---:|---|
| mmap + stride 抽样 | 局部 9.4ms（比 16ms 快），**整流程 26.9ms**（慢 60%） | stride 抽样跨页读 → 磁盘 I/O 变随机；且行/列步长不同导致形状畸形 (1024, 1003) |
| 整数盒平均（避开 float32） | **57.5ms**（比现状 9ms 慢 6 倍） | numpy 的 uint32 归约不优化 |
| 逐行 seek 只读需要的行 | 14.7ms（1024 次系统调用） | 比读全帧还慢 |

**教训**：微基准（只测一个函数）会骗人。**必须测完整链路**——
mmap 在微基准里快 1.7 倍，整流程却慢 60%。微基准只用来"排除明显更差的"，
不作为采纳依据。

### 8.8 🔴 多线程 + SQLite：连接必须每线程独立

缩略图放到 `QThreadPool` 后发现 `cache.py` 用的是**全局单连接 +
`check_same_thread=False`**。这在单线程下没问题，多线程下：

- SQLite 连接内部有事务状态，跨线程共享会偶发 `database is locked`；
- WAL 模式下多个写者共用一个连接，锁竞争下超时概率明显升高。

**修法**：按 `threading.get_ident()` 分连接，每个线程懒加载自己的。
连接本身很轻（打开一个文件），开销可忽略。实测 4 线程 × 30 次读写零错误。

### 8.9 🔴 Qt 跨线程的三条铁律

缩略图后台化的规则（`lumen/ui/file_panel.py`）：

1. **worker 线程不许碰任何 QWidget/QPixmap**。`QPixmap` 必须在 GUI 线程创建
   （不是"应该"，是 Qt 的硬要求）。
2. **结果通过信号回 GUI 线程**再转成图标。用 `QueuedConnection` 明确跨线程。
3. **序号（generation）防过期覆盖**。切目录后旧任务仍会陆续回来，
   不挡掉就会把上一个目录的缩略图贴到新列表上。

---

## 9. P0/P1 新踩的坑（2026-12-16）

### 9.1 🔴 压缩 DICOM 多帧不能 `ds.pixel_array` —— 必须按帧解码

`pydicom` 的 `ds.pixel_array` 会把整条序列一次解出（60 帧 512²×16bit ≈ +100MB、
峰值 +200MB）。P0 拍板用按帧 API：

```python
from pydicom.pixels import pixel_array
arr = pixel_array(str(path), index=i)      # 只解第 i 帧，与总帧数无关
```

- pydicom 3.0.2 的 `pydicom.pixels.get_decoder()` **不接受 `index=` 关键字**
  （会 `TypeError`），别照文档猜，直接测。
- 压缩单帧传 `index=0` 也合法；`pydicom.pixels.pixel_array` 对未压缩语法同样可用，
  所以它能统一兜底 seek 失败的路径（RGB、非标准布局）。
- 测试 `test_compressed_multiframe_decodes_requested_frame_only` 用 monkeypatch
  记录 `pixel_array(source, index=…)` 的参数，锁死“不许整包解码”。

### 9.2 🔴 pylibjpeg 打包：包名是 `pylibjpeg` / `libjpeg` / `openjpeg`

- **没有** `pylibjpeg_libjpeg`、`pylibjpeg_openjpeg` 这两个顶层 import 名——
  实际安装出来的顶层包叫 `libjpeg` 与 `openjpeg`（`pylibjpeg` 是公共入口）。
  写 `hiddenimports=["pylibjpeg_libjpeg"]` 等于没收集，exe 里 J2K 还是打不开。
- `lumen.spec` 用 `PyInstaller.utils.hooks.collect_all(pkg)` 逐个收
  `("pylibjpeg", "libjpeg", "openjpeg", "rawpy", "pillow_heif")`，二进制与数据文件一起进包；
  没装的包 `find_spec` 为 None 就跳过，不挡打包。
- 依赖写进 `pyproject.toml` 主依赖，CI/本地 `pip install -e .` 自动拿到；
  `tools/make_samples.py` 里补了 `JPEG2000Lossless` 压缩样本（没有编码器时跳过并提示）。
- 🔴 2026-12-17 起 `rawpy` 与 `pillow-heif` 也从"可选"升为**主依赖**（替换看图软件必须内置
  RAW / HEIC）。`lumen.spec` 的 `_REQUIRED_DECODERS` 会检查五个包
  （`pylibjpeg` / `libjpeg` / `openjpeg` / `rawpy` / `pillow_heif`），缺任一直接
  `SystemExit`，防止 CI 悄悄产出不支持 RAW/HEIC 的残缺包。两者在 PyPI 上覆盖
  win_amd64 / manylinux_2_28_x86_64 / macos_11_arm64 的 cp311–cp313 wheel。
- 🔴 `collect_all("rawpy")` 会连 `rawpy.enhance` 一起收进来，它顶部 `import cv2`，
  PyInstaller 进而把**整个 OpenCV（实测 +134MB：cv2 112MB + libx265 22MB）**打进包。
  `lumen.spec` 里从 hiddenimports 剔除 `rawpy.enhance`，并把 `cv2` / `torch` 等
  本机别的项目的大包写进 `excludes` 兜底。2026-12-17 实测目录版 311MB → 199MB。
- `tools/stamp_version.py 0.2.0` 写入版本后本地构建 `Lumen.exe --version` 输出
  `Lumen v0.2.0`；`packaging/windows/test_installer.ps1` 现在默认从 `_version.py`
  读版本（也支持 `-Version 0.2.0` 覆盖），不再硬编码 `0.1.0-test`。
- 编码样本时 `ds.compress(uid)` 前 `file_meta.TransferSyntaxUID` **必须是未压缩语法**，
  否则 `ValueError: Only uncompressed datasets may be compressed`。

### 9.3 🟡 VOI LUT 的 LUTData 可能是 bytes，且位宽不总跟 Descriptor 一致

`LUTDescriptor=[256,0,8]`，但 `LUTData` 按 OW 写回来可能是 512 字节（16bit 编码）。
解析时按 `len(raw)` 判断：`>= n*2` 的 bytes 按 `uint16` 读，否则按 `uint8`；
16bit 输出表（Descriptor 第三值 >8）再线性压到显示 8bit。按 Descriptor 硬切会拿到错位数据。
坏条目一律跳过，不能挡住打开文件。

### 9.4 🔴 测量叠加层用 `sceneTransform()` + `viewportTransform()`，别自己算旋转

- 顶点只存**源图像素坐标**；画线时 `item.sceneTransform().map(QPointF(ix, iy))` 映射到场景，
  再 `viewportTransform().map(scene_pt)` 得到视口坐标画把手/标签（`painter.resetTransform()` 后固定像素尺寸）。
  这样旋转 90°、换解码宽度（降采样变了）、窗口缩放都自动贴合。
- `QTransform.inverted()` 在 PySide6 返回 **`(transform, bool)` 元组**；直接 `.map()` 会 `TypeError`。
- `QGraphicsView.mapToScene` 没有 `QPointF` 重载（老坑 §2.2），视口→源坐标统一走
  `viewportTransform().inverted()[0].map(QPointF(pos))`，不碰 `mapToScene`。
- 测量模式 **Esc 必须比“关闭窗口”先处理**：`keyPressEvent` 里先判断
  `view.measure_tool() is not None` → `cancel_measure_draft()` / 退出测量，否则 Esc 直接把看图窗口关了。
- 中键平移是测量模式下唯一不冲突的平移方式（左键画标注、右键仍留给调窗）。

### 9.5 🟡 直方图与 ROI 统计都要防“顺手读整图”

- 直方图输入是**显示数组**（已降采样），计数前再抽样到 ≤100 万像素：
  256 bin `bincount` 在 9M 像素上 ~8ms，调窗拖拽 60fps 会卡；抽到 1M 后 <2ms。
  纵轴用 `log1p`，否则 DR 暗背景峰把尾部压没。RGB 用整数亮度
  `(77R+150G+29B)>>8`（uint16 运算，不产生 float32 大中间量）。
- 矩形 ROI 统计要原始值，但**超过 `max_full_pixels` 时不许 `read(frame, None)`**：
  改读 `read(frame, 1024)` 降采样原始数组并传 `source_scale = 源宽/数组宽`，
  面积按 `scale²` 折算；均值/标准差只基于降采样像素（足够判断曝光）。
- 注意 `DicomSource.read(index, None)` 会把 `_cache` 置 None（只缓存降采样帧的约定），
  测量后下一轮调窗会重解一帧，可接受，不要为了 ROI 把全帧塞进缓存。

### 9.6 🔴 更新/导出：本机写入失败是“致命”，不能当网络失败去重试镜像

`UpdateError` 分两类：网络失败 → 换镜像/直连重试；**本机写入失败**（磁盘满 ENOSPC、
winerror 39/112；被占用 winerror 32/33；无权限 5/13）→ 用 `_FatalUpdateError` 立即抛出。
否则一个磁盘满会白白把 3 个镜像 + 直连各下载一遍，最后还给一句 "HTTP xxx" 类不痛不痒的错误。
- Windows 共享冲突（winerror 32/33）和磁盘满是 `OSError` 的不同分支，光看 `errno` 抓不到，必须看 `winerror`。
- `Part.unlink(missing_ok=True)` 自己也可能因为文件被占用抛异常——必须 `_safe_unlink`，
  否则清理动作会盖住原始失败。
- `ExportDialog.closeEvent`：线程还在跑时 `quit()+wait()` 超时后必须 `event.ignore()` 并置
  `_close_when_done=True`，等 `_on_finished` 里再 `accept()`；直接关掉对话框会让
  QThread 在运行中被销毁 → 进程崩溃。
- 导出 `_save` 写到一半失败要删掉半截输出（只删本次新建/覆盖的路径），不让用户拿到 0 字节文件。

### 9.7 🟡 27Mpx 内存护栏：样本要分带生成，探针要覆盖 GUI 载入链路

- 一次性用 float32 生成 6000×4500 图会吃 300MB+ 中间量，小内存 CI 会看到“生成脚本自己 OOM”；
  `make_big_photo` 按 256 行分带计算，峰值只有几十 MB。
- 护栏两条：`jpeg_27mpx`（`open_source.render(0,1400)` 实测 7.0–8.0MB）与
  `jpeg_27mpx_gui`（主窗口 `open_path` 实测 6.7–7.1MB，含 QPixmap/直方图整条链路）。
  阈值 30MB；全量解码 27Mpx RGB 是 81MB + 中间量 ≈110MB，差 14 倍一眼可辨。
- `tools/gui_probe.py --all` 要跳过隐藏文件：`samples/.gitkeep` 会被 `rglob("*")` 当成样本，
  导致“成功 N-1 / N”的假红。过滤 `p.name.startswith(".")` 与 `.json`。

### 9.8 🟡 播放预读的线程边界

- 预读任务在 `QThreadPool(maxThreadCount=1)` 里跑，使用**独立的 `ImageSource` 实例**：
  不能和 GUI 线程共用 `self._source`（`DicomSource._cache` 是单槽，两个线程互相覆盖）。
- 换文件/调窗/改宽度时 `_prefetch_epoch += 1`、清空 `FrameWindow` 与队列、`pool.clear()`；
  旧任务回传的 `epoch` 不匹配直接丢弃（与缩略图 generation 同一套路）。
- 播放时 `_goto_frame` 必须 `frame_cache.set_center(index)` 让窗口外旧帧立刻逐出，
  否则内存随帧数增长；缓存命中时也不重建信息面板树（10fps 重建 QTreeWidget 会卡）。

---

## 10. 裸 RAW 兼容（2026-12-23）

### 10.1 🔴 「缺尺寸」不是「缺依赖」：sidecar 不能是唯一入口

现场 `3.raw`（4,680,000 B = 1300×1800×uint16 小端单通道无头）打开后整页红字「缺依赖」，
实际是 `BareRawSource` 找不到 `.raw.json` 就抛 `DecoderUnavailable`。ImageJ 的做法是问人要
width/height。现在的优先级：sidecar → 显式 override → 自动推断（`PREFIX_SPECS` 前缀 /
`BYTE_SPECS` 字节数，**只认「推算字节数 == 文件大小」**，候选表里只放已核对的规格）→
`RawGeometryRequired`（带 `suggested` 预填）给 UI 弹「RAW 参数」框。
字节数反推不唯一（4,680,000 可拆多种宽高）—— 候选表之外绝不猜，猜错就是斜纹/撕裂。

### 10.2 🔴 裸 RAW 不能套 auto_normalize：0 黑边把有效区压成二十来个灰阶

实测 3.raw：有效像元 96.64%，P0.5~P99.5 = 10198~11482，黑边 0 占 3.36%。全图 min/max 映射后
有效区只落在 8bit 的 195~215（PE 样本更惨：88.6~93.9，约 5 级）。修法：`robust_display()`
剔除 `0` 与占位码 `20000`，只在有效像元内取 P0.5~P99.5，有效区外压黑（改后 3.raw 有效区
8bit 跨度 → 50~243）。锁定测试：`test_robust_display_fixes_washed_out_mask`，断言"稳健窗跨度 > 180 且旧
auto_normalize 跨度 < 30"，防止以后有人改回全图 min/max。

### 10.3 🔴 裸 RAW 不走 meta 缓存：缓存键里没有 sidecar

`cache._stat_key` = 路径 + RAW 自身 mtime + size。改 `.raw.json` 或换 override 时 RAW 没变，
旧 meta 会被命中 → 仍是旧宽高。`registry.open_source` 对 `kind == "bareraw"` 始终绕过缓存；
`write_sidecar()` 另外调 `cache.drop_file()` 清缩略图缓存（缩略图键同样只有 RAW 自身 stat）。
锁定测试：`test_override_applies_and_bypasses_meta_cache`、`test_bare_raw_skips_meta_cache`。

### 10.4 ⚪ 校验严格等号；未知规格才弹框，保存参数用独立按钮

`validate_geometry` 只有 `偏移 + 宽×高×通道×字节 == 文件大小` 才允许「确认打开」；尾部多出也
拒绝（最典型的错误就是宽填错一点，显示会斜纹/切边）。（2026-12-30 起改为「能确定参数就
直接打开，只有未知规格才弹框」，见 10.6；对话框预填优先级：描述文件 > 文件头 > 推断 > 候选。）
顶部标注「参数来源：描述文件 3.raw.json / 文件头 IRAW v1 / 自动推断（…）」。手动修改后点「保存参数到
3.raw.json」按钮即 `write_sidecar` 物理写盘（校验通过才可点）；「确认打开」本身不写盘。
主窗口 `_load_file` 把对话框确认的值当 `raw_override` 传下去，保证显示与对话框完全一致
（不依赖磁盘上可能被改过的 sidecar）。`bit_depth` 填 16：现有 `read()` 对 `bits<16` 且
`max<2^bits` 会左移对齐，填 14 会把 10198 这类值再 ×4（相对比例不变但窗值与直觉不符）。

### 10.5 🔴 导出 8bit 必须走 `src.render()`，不能 `read() + auto_normalize()`

现场：裸 RAW 屏幕显示正常（稳健窗），导出 PNG 却整体发白、条纹变淡。根因是
`export._source_to_array` 的 8bit 分支只对 `DicomSource` 调了 `render()`，其余源走
`src.read()` + `auto_normalize()` —— 重新掉进 0 黑边把有效区压成二十来个灰阶的老坑。
修法：非 DICOM 的 8bit 导出统一 `src.render(frame, target_w)`（RasterSource /
CameraRawSource 的 render 本就是 read+auto_normalize，行为不变；BareRawSource 走稳健窗）。
另一个坑：导出线程重新 `open_source` 时不带对话框确认的 override —— 未知规格裸 RAW 会失败，
已知规格会按推断值导出错图。现在 `export_files(..., raw_overrides={str(path): cfg})`
透传到 `_export_one → open_source`，`main_window` 记住 `_raw_override` 并传给 `ExportDialog`。
锁定测试：`test_export_8bit_png_uses_display_robust_window`、
`test_export_uses_raw_override_without_sidecar`、`test_main_window_export_passes_current_raw_override`。

### 10.6 🔴 每次打开都弹框太烦；有头 / 有 sidecar / 可推断应直接开（2026-12-30）

上一版为满足"二次确认"把 `_load_file` 写成：`.raw` 后缀一律先弹框 —— 结果连有 `.raw.json`、
PE/PP/PF 推断、带 `IRAW` 文件头的 RAW 每次打开都要点一次，现场反馈"太麻烦"。改为按优先级解析：
**override > sidecar > 自描述文件头 > 已知规格推断 > 才弹框**（优先级下沉到 `BareRawSource`，
`_load_file` 不再按后缀拦截，只在 `except RawGeometryRequired` 时弹框）。同时修掉一个潜伏 bug：
以前 `BareRawSource` 是 sidecar > override，对话框/菜单改出来的 override 在有 sidecar 时
会被忽略 —— 现在 override 最高。新增头部嗅探：
- `sniff_iraw()`：`IRAW` v1 自描述头（magic `IRAW` + 7×uint32：version/header_bytes/width/
  height/bit_depth/channels/byte_order），32B 起，仅当 `header_bytes + 宽×高×通道×字节 == 文件大小`
  时命中；测试样本 `_scratch/headered_raw/headered_1300x1800_16bit.raw`；
- `registry.sniff_tiff_kind()`：`.raw` 先嗅魔数 `II*\0` / `MM\0*`，IFD0 带 `DNGVersion`(50706)
  的走 `CameraRawSource`（rawpy），普通 TIFF 走 `RasterSource`（Pillow）；
- `.raw/.bin16/.gray16` 后缀一律绕过 meta 缓存（嗅探/sidecar 变化在缓存键里看不到）。
菜单新增「工具 → RAW 参数…」（`act_raw_params` → `_open_raw_params`），用当前 `source.config()`
预填（`RawGeometryDialog(initial=...)`），确认后 `_load_file(path, raw_override=cfg)` 重载；
未知规格打开时仍弹框（`_ask_raw_geometry` → `RawGeometryDialog`）。
锁定测试：`test_open_headered_raw_without_dialog_or_sidecar`、`test_tiff_and_dng_sniff_for_raw_suffix`、
`test_main_window_inferable_raw_opens_without_dialog`、`test_main_window_sidecar_raw_opens_without_dialog`、
`test_main_window_headered_raw_opens_without_dialog`、`test_main_window_raw_params_menu_reloads_with_initial`。

---

## 11. 改动前自查清单

提交前过一遍，能挡掉大部分低级事故：

- [ ] 新增的像素访问是否都带了 `target_w`？有没有哪条路径偷偷 `read()` 全图？
- [ ] 16bit 路径有没有中途 `astype(np.float32)`？
- [ ] 新写的缩放/裁切逻辑，在**目标尺寸 > 原图一半**时还对吗？（降采样事故的触发条件）
- [ ] 新增的 Qt 控件在 `theme.py` 里有没有对应 QSS？下拉框的 popup 单独写了吗？
- [ ] 有没有用 `fitInView` / `mapToScene(QPointF)` / `img = img.convertToColorSpace()`？（三个已踩过的 API 坑）
- [ ] 异常路径：文件不存在 / 损坏 / 被占用 / 缺依赖，四种情况是否都给了可读提示且不崩窗口？
- [ ] 改了 `_version.py` 的语义吗？CI 注入还成立吗？
- [ ] 新增依赖：`pyproject.toml`、`lumen.spec` 的 `hiddenimports`、安装包体积三处都要同步。
- [ ] 跑 `python tools/syntax_check.py && python -m pytest tests\ -q`（应为 48 文件 / 414 通过）。
- [ ] 这次踩的坑补进本文档了吗？
