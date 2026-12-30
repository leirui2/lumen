# Lumen 开发计划

> 更新：2026-12-30 · 当前版本 **v0.2.4**（RAW 头部嗅探 + 已知参数免弹框）· 测试 **414 通过** · 代码约 11,550 行 Python
> **P0 / P1 已于 2026-12-16 全部完成**（详见 §4.1），下一阶段从 P2 开始。

---

## 1. 项目定位

**一个窗口里同时对付三类格式的 Windows 看图器：DICOM 序列、相机 RAW、常见位图。**

### 要解决的场景

工业视觉与医疗影像的日常看图痛点：系统自带的"照片"打不开 DICOM，ImageJ 打开 27Mpx 照片慢且丑，专业 PACS 客户端装一台要授权。
实际高频场景是：**打开一个装着几百张 3072×3072 16bit 工业 DR 的目录，快速翻看、判断曝光是否正常、导出成能发微信的格式。**

### 目标

| 目标 | 量化口径 |
|---|---|
| 大图不炸内存 | 27Mpx 图适应显示增量 ≤ 20MB；1 亿像素有明确上限保护 |
| 打开快 | 20 张 3072² 目录二次打开 ≤ 100ms；单张切换 ≤ 80ms |
| 格式覆盖 | DICOM（未压缩 + 常见压缩语法）、相机 RAW、RAW 裸数据（sidecar / 自动推断 / 对话框参数）、JPEG/PNG/TIFF/WebP/BMP/GIF/SVG |
| 数据不失真 | 16bit 导出逐像素无损；16bit 全程不转 float32 |
| 交付可用 | 免安装单 exe + 安装包，双击即用，无需装 Python |

### 非目标（明确不做）

- **不做非破坏编辑之外的写入。** 调整（窗宽窗位/亮度/伪彩）只在内存，导出另存。
- **不做 PACS 客户端。** 不连 DICOM 网络服务（C-STORE/C-FIND），只读本地文件。
- **不做通用图片编辑器。** 无图层、无选区、无滤镜链。
- **不追 macOS / Linux 的体验完整性。** 构建产物提供，但只在 Windows 上做验收。

### 技术选型

**Python 3.11+ / PySide6（Qt6）/ numpy / Pillow / pydicom。**

选型不是拍脑袋，是先量化再决定（完整数据见 [README](../README.md#为什么是-pyside6-而不是-c)）：

| 运行时 | 空窗工作集 | 结论 |
|---|---:|---|
| 裸 CPython 3.13 | 18.0 MB | — |
| + tkinter 空窗 | 29.0 MB | 内存最低，但无平滑缩放/GPU/16bit/ICC，直接排除 |
| + PySide6 QApplication | 43.1 MB | 选它 |
| Qt6 C++ release | 22–28 MB（经验值） | 省 15–20MB，但开发周期 3–4 个月 vs 4–5 周 |

**关键判断**：语言差异是 15–20MB 量级，而一张 27Mpx 图全量解码就是 100MB 级。
同一张 6000×4500 JPEG：全量解 RGB **+103.6MB/176ms**，`draft()` 1/4 降采样 **+6.5MB/113ms**——差 16 倍。
DICOM 200 帧更极端：全量 `pixel_array` **+100MB/19.6ms**，按帧 seek **+0.5MB/0.5ms**——差 200 倍。

所以**先赢在解码策略，语言只是常数项**。同时 `ImageSource` 抽象保留了把热点下沉到 C++ 的路径（见 §6 风险 R3）。

---

## 2. 三条不可妥协的设计红线

这三条写在 `lumen/__init__.py` 的模块注释里，任何改动都不能破：

1. **UI 永远拿不到整图。** 所有像素访问走 `ImageSource.read(index, target_w=...)` / `render()`，按视口需要降采样。
2. **16bit 全程 16bit。** 只在最后合成显示那一步用 LUT 查窗到 uint8，中间绝不转 float32（直接翻倍）。
3. **任何全量驻留都有上限。** 大图从 1:1 退回适应窗口时重新按视口降采样解码，释放全分辨率纹理（实测 182.4 → 145.4MB）。

配套的四条实现约定：

- 显示用 `QImage` 分块 + `QPainter`，不做全图 `QPixmap`（Windows 上会走 GPU 纹理，103MB，且部分老卡 `GL_MAX_TEXTURE_SIZE` 只有 16384）。
- DICOM 序列按帧寻址，不整包读；缓存只留当前帧 ± 窗口。
- RAW 单张独占：demosaic 后内存 ×4，用完立刻释放。
- 缩略图与元数据落磁盘缓存（SQLite），重启不重算。

---

## 3. 里程碑总览

| 里程碑 | 内容 | 状态 | 验收口径 |
|---|---|---|---|
| **M0 论证** | 语言选型、内存模型、架构定案 | ✅ 完成 | 三张基准表（运行时/解码策略/DICOM 多帧）落文档 |
| **M1 骨架** | 窗口、三栏布局、缩放平移旋转、格式注册、错误兜底 | ✅ 完成 | 双击打开任意支持格式不崩；坏文件显示错误页而非堆栈 |
| **M2 性能与缓存** | 视口驱动解码、LUT 查窗、SQLite 缓存、大图保护 | ✅ 完成 | 20 张 3072² 目录二次打开 ≤ 100ms（实测 96ms） |
| **M3 DICOM 增强** | 多帧播放、VOI LUT、伪彩、测量 | ✅ 完成 | 播放（空格/fps/±32 帧预读）、文件 VOI LUT、4 套内置伪彩、长度/角度/矩形 ROI 全部落地 |
| **M4 RAW 增强** | demosaic 选项、白平衡/曝光、导出 | ✅ 完成（白平衡固定相机 WB） | demosaic 算法（AHD/DCB/VNG/PPG/LINEAR）与 half_size 开关可在「工具 → RAW 解码选项」配置 |
| **M5 发布工程** | 打包、安装包、CI/CD、自动更新、单实例 | ✅ 完成 | 三平台 8 产物；推送即发布；应用内可更新 |

### 版本演进（已发布）

| 版本 | 主题 | 关键内容 |
|---|---|---|
| v0.1.0.11 | 首个可发布版 | 8 个产物（Win 便携/安装包/zip、Linux 便携/AppImage/deb/tar.gz、SHA256SUMS） |
| v0.1.0.12–.14 | CI 修复 | workflow 语法、Inno Setup 路径、Linux offscreen 依赖、macOS 降级为可选 |
| v0.1.0.15 | 自动更新 | 检查/下载/校验/拉起安装器；修 `/releases/latest` 对全预发布仓库恒 404 |
| v0.1.0.16 | 托盘 | 窗口图标 + 系统托盘；关闭/最小化收托盘，Ctrl+Q 真退出 |
| v0.1.0.17–.18 | 版本号 | 构建注入版本、`--version` 自检；修"装完新版仍显示 v0.1.0 且无限提示" |
| v0.1.0.19 | 六项优化 | 大图保护、SQLite 缓存（10.5×）、ICC、右键调窗、多文件拖拽、FilePanel 接口 |
| **v0.1.0.20** | 单实例 | QLocalServer 守卫；再点图标唤醒已有窗口，不再开第二个进程 |
| **v0.2.0** | P0 + P1 交付 | 压缩 DICOM 内置解码、多帧播放预读、异常兜底、27Mpx 内存护栏、测量工具、VOI LUT/伪彩、RAW 解码选项、直方图面板 |
| **v0.2.1** | 更新弹窗卡死修复 | 静默更新回调改排队回主线程（原为 worker 线程直连）；菜单/模态框打开时延后弹窗；关闭窗口时收更新线程 |
| **v0.2.2** | 裸 RAW 兼容 | 已知规格自动推断（前缀/字节数）、每次打开弹「RAW 参数」框显示来源并可确认/修改、按钮保存 `.raw.json`、16bit 灰度稳健窗（剔除 0 遮罩/20000 占位码） |
| **v0.2.3** | 导出 8bit 发白修复 | 非 DICOM 的 8bit 导出改走 `src.render()`（与屏显同一稳健窗）；导出透传 `raw_overrides`，未保存 `.raw.json` 时沿用对话框确认参数 |
| **v0.2.4** | RAW 头部嗅探 + 免弹框 | `.raw` 自动嗅探 `IRAW` 自描述头与 TIFF/DNG 容器（走对应解码器）；可推断 / 有 `.raw.json` / 有头直接打开，仅未知规格弹框；工具 → RAW 参数… 随时手动改 |

---

## 4. 后续计划

按"用户可感知的损失"排序，不按技术兴趣排序。

### 4.1 P0 / P1 本轮交付（2026-12-16，全部完成）

| # | 事项 | 状态 | 实现要点 | 验收测试 |
|---|---|---|---|---|
| P0-1 | DICOM 压缩语法内置解码 | ✅ | pylibjpeg 三个包升为核心依赖；`DicomSource` 压缩帧走 `pydicom.pixels.pixel_array(path, index=i)` 按帧解码；缺解码器给可读安装提示；`lumen.spec` 用 `collect_all` 收 `pylibjpeg` / `libjpeg` / `openjpeg`（含二进制） | `test_dicom_compressed.py`（5 项）、J2K 压缩样本 `ct_j2k_single_512.dcm` / `ct_j2k_series_8.dcm`、gui_probe 均 OK |
| P0-2 | 多帧序列播放与预读 | ✅ | `core/frames.py`：`PlaybackState` + `FrameWindow`（±32 帧 / 192MB 有界）+ `prefetch_order`；后台单线程预读（独立 ImageSource，不碰 GUI 线程缓存）；空格播放、状态栏 fps 1–60 持久化；调窗/换文件/换宽度作废 | `test_frames.py`（10 项）、`test_playback_measure_ui.py` 播放/预读有界 4 项 |
| P0-3 | 异常兜底全覆盖 | ✅ | `friendly_error()` 统一翻译磁盘满/占用/权限/只读/断网/超时；覆盖解码、导出线程、缓存写入、更新下载与安装拉起；本机写入失败不重试镜像；`.part` 安全清理；导出对话框线程关闭保护 | `test_error_paths.py`（20 项） |
| P0-4 | 内存回归测试 | ✅ | 27Mpx（6000×4500）样本分带生成；`mem_guard_probe` 新增 `jpeg_27mpx` 与 `jpeg_27mpx_gui` 场景；阈值 30MB（实测 7.0–8.0 / 6.7–7.1MB，全量解码约 110MB） | `test_memory_guard.py`（4 项，含 27Mpx 渲染与主窗口载入） |
| P1-1 | 测量工具 | ✅ | `core/measure.py` 长度/角度/矩形 ROI（均值/标准差/面积，PixelSpacing 换算 mm/mm²，rescale 到物理值）；`ImageView` 源坐标叠加层（旋转/缩放贴合）；M / Shift+M / Ctrl+M / Ctrl+Shift+M；Esc 优先取消/退出测量不关窗 | `test_measure.py`（12 项）、`test_playback_measure_ui.py` 3 项 |
| P1-2 | VOI LUT / 伪彩 | ✅ | `core/colormap.py` 4 套内置 LUT（灰度反相/热力/彩虹 + 灰度）；`parse_voi_luts` / `apply_voi_lut` 支持 `VOILUTSequence` 与 8/16bit 输出；DICOM 按“先 rescale 再查表”；「视图 → 伪彩」菜单随文件重建 | `test_colormap.py`（7 项）、UI 联动 2 项 |
| P1-3 | RAW demosaic 选项 | ✅ | `raw_demosaic`（AHD/DCB/VNG/PPG/LINEAR，非法回退 AHD）与 `raw_half_size` 写入设置；`raw.py` 透传 `demosaic_algorithm` / `half_size`；「工具 → RAW 解码选项…」对话框 | `test_raw_options.py`（4 项） |
| P1-4 | 直方图面板 | ✅ | `core/histogram.py` 256 级计数（RGB 整数亮度，≤100 万像素抽样）；`ui/histogram.py` 绘制（纵轴 log1p）；`InfoPanel` 顶部可折叠，载入/调窗实时刷新 | `test_histogram.py`（6 项，含调窗分布变化） |

**本轮验证**：`syntax_check` 47 文件通过；`pytest tests/ -q` **387 passed**；`gui_probe --all` 13/15 OK（2 个损坏样本属预期）；27Mpx 内存探针见上。

### P2 — 体验与规模化（下一阶段）

| # | 事项 | 说明 |
|---|---|---|
| P2-1 | mipmap 金字塔 | 大图连续缩放时避免反复重解；按 1/2、1/4、1/8 预生成 |
| P2-2 | 十万张目录 | 现在文件列表一次性建 `QListWidget` item；上万文件会卡。需虚拟列表 + 后台索引 |
| P2-3 | 文件关联 | 安装包注册 `.dcm/.dicom/.cr2/.nef/...`，双击直接打开（单实例已就绪，正好接得住） |
| P2-4 | 设置界面 | 现在只能手改 `%APPDATA%\Lumen\settings.json`；常用项（棋盘格、关闭到托盘、缓存上限）做成 UI |

### 明确推迟

- **多标签页 / 多窗口**：架构改动大，当前"打开文件夹 + 翻页"已覆盖 90% 场景。
- **DICOM 网络（C-FIND/C-MOVE）**：需要 PACS 联调环境，不在个人项目范围内。
- **macOS 签名与公证**：账户没有可用 macOS runner（见 notes），且无 Apple 开发者账号。

---

## 5. 排期估算（单人）

| 迭代 | 内容 | 估时 |
|---|---|---|
| 迭代 1 | P0-1 + P0-3 + P0-4 | 5–7 天 |
| 迭代 2 | P0-2 + P1-4（播放 + 直方图，都是"帧循环 + 重绘"同一套骨架） | 4–6 天 |
| 迭代 3 | P1-1 + P1-2（测量 + 伪彩，都要动渲染管线） | 7–10 天 |
| 迭代 4 | P1-3 + P2-4 | 3–5 天 |
| 迭代 5 | P2-1 + P2-2（性能专项，需先写基准） | 6–8 天 |

历史校准：M1 骨架 3 天、批量导出 2 天、CI/CD 打通 3 天（其中 1.5 天在跟 GitHub Actions 的坑缠斗）、自动更新 2 天、单实例 0.5 天。
**经验系数**：涉及 Qt 渲染管线的估算 ×1.5；涉及 GitHub Actions 的估算 ×2。

---

## 6. 风险与对策

| # | 风险 | 影响 | 对策 |
|---|---|---|---|
| R1 | **PySide6 版本升级破坏 API** | 高。已经踩过 `convertToColorSpace()` 原地修改且返回 None、`mapToScene` 无 QPointF 重载 | `pyproject.toml` 锁 `PySide6-Essentials>=6.6,<7`；升级前必须跑全量测试 + `tools/gui_probe.py --all` 截图目检 |
| R2 | **DICOM 压缩语法依赖链重** | 中。pylibjpeg 系列打包后体积 +20MB | 只在安装包里内置，便携版按需提示；或改用 `pydicom` 的 `pylibjpeg` 可选依赖 |
| R3 | **Python 解码大图仍不够快** | 中。1 亿像素 1:1 要 1.25 秒 | 已加 16384 边长 / 6000 万像素双上限；真到瓶颈时把 `downsample`+`window_int` 用 pybind11 写成 C 扩展（接口已按纯函数设计，替换成本低） |
| R4 | **macOS/Linux 产物无人验收** | 低。构建成功但可能一启动就崩 | README 明确标注"实验性"；release notes 写清楚只在 Windows 验收 |
| R5 | **自动更新拉起的安装器被占用** | 中。exe 正在运行时装包会失败 | 已用 `lumen_update.bat` 轮询主进程 PID 后延迟启动；若用户手动装则提示先退出 |
| R6 | **缓存目录无限增长** | 低。缩略图按 6 万行 prune，但 PNG 文件本身不清理 | 待做：缓存目录按总大小（默认 2GB）LRU 清理 |

---

## 7. 版本号与发布约定

### 版本号格式

`MAJOR.MINOR.PATCH.BUILD`，例如 `0.1.0.20`。

- `VERSION` / `BUILD_NUMBER` 唯一来源是 `lumen/_version.py`。
- **本地/正式版 `BUILD_NUMBER = 0`，显示 `v0.1.0`；CI 构建时由 `tools/stamp_version.py` 注入真实构建号。**
- 手工发版（打 tag）时 tag 用 `v0.1.0.20` 这种带构建号的形式，CI 会从 tag 反解并注入。

### 三种触发

| 触发 | 结果 |
|---|---|
| push 到 `main` | 自动构建 + 发布**预发布**版 `0.1.0.<run_number>` |
| push tag `v*` | 构建 + 发布**正式**版，tag 即版本 |
| 手动 `workflow_dispatch` | 只构建，不发布（用于验证打包） |

### 发版检查清单

1. `python tools/syntax_check.py` — 48 个文件语法闸门
2. `python -m pytest tests\ -q` — 414 用例
3. `python tools/gui_probe.py --all` — 15 个样本截图目检，确认 13 OK + 2 预期 ERR（含 2 个 J2K 压缩 DICOM 与 1 张 27Mpx 大图）
4. 本地 `python -m PyInstaller lumen.spec` 打一次包，跑 `Lumen.exe --version` 核对版本
5. `git tag v0.1.0.N && git push origin main --tags`（本机只能 SSH）
6. 等 release 出来，**下载安装包实装一次**，确认版本号、托盘、单实例三项

---

## 8. 完成定义（DoD）

一个功能算"做完"，要同时满足：

- [ ] `core/` 层有纯函数实现，能被单测直接调用（不依赖 QApplication）
- [ ] 有对应测试；修 bug 的测试必须能在**修复前失败、修复后通过**（不是补一个恒真断言）
- [ ] 全量 `pytest` 通过，`tools/syntax_check.py` 通过
- [ ] `tools/gui_probe.py --all` 截图无异常（新增界面要有对应截图）
- [ ] 涉及内存的改动，在 `tools/mem_probe.py` 里补一组数字，写进 README
- [ ] 踩到的坑写进 [notes.md](notes.md)——**不写等于没修**，下一个人会再踩一次
