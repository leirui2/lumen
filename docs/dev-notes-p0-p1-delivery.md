# 开发记录：P0 + P1 全部交付（2026-12-16）

> 范围：`doc/development-plan.md` §4 中 P0-1 ~ P0-4、P1-1 ~ P1-4 八项一次性完成。
> 验证：`syntax_check` 47 文件通过 · `pytest tests/ -q` **387 passed** · `gui_probe --all` 13/15 OK（2 坏样本属预期）。

## 变更清单

| 事项 | 新增/修改文件 | 说明 |
|---|---|---|
| P0-1 压缩 DICOM 内置解码 | `lumen/core/dicom.py`、`pyproject.toml`、`lumen.spec`、`tools/make_samples.py`、`tests/test_dicom_compressed.py` | 按帧 `pixel_array(path, index=i)`；pylibjpeg 三包主依赖 + `collect_all` 打包；J2K 样本 2 个 |
| P0-2 多帧播放与预读 | `lumen/core/frames.py`、`lumen/ui/main_window.py`、`tests/test_frames.py`、`tests/test_playback_measure_ui.py` | `PlaybackState` / `FrameWindow`（±32 帧 + 192MB）/ `prefetch_order`；空格播放、fps 1–60 持久化；独立 ImageSource 单线程预读 |
| P0-3 异常兜底 | `lumen/core/errors.py`、`export.py`、`updater.py`、`ui/export_dialog.py`、`ui/update_dialog.py`、`tests/test_error_paths.py` | `friendly_error()`；本机写入失败 fatal 不重试镜像；安全删 `.part`；导出线程关闭保护；缓存损坏降级；坏 JSON/HTML 拦截提示 |
| P0-4 内存护栏 | `tools/make_samples.py`、`tools/mem_guard_probe.py`、`tests/test_memory_guard.py` | 分带生成 27Mpx 样本；新增 `jpeg_27mpx`（7–8MB）与 `jpeg_27mpx_gui`（6.7–7.1MB）场景，阈值 30MB |
| P1-1 测量工具 | `lumen/core/measure.py`、`lumen/ui/image_view.py`、`lumen/ui/main_window.py`、`tests/test_measure.py` | 长度/角度/矩形 ROI（PixelSpacing + rescale）；源坐标叠加层 + cosmetic 绘制；M/Shift+M/Ctrl+M/Esc |
| P1-2 VOI LUT/伪彩 | `lumen/core/colormap.py`、`dicom.py`、`source.py`、`main_window.py`、`tests/test_colormap.py` | 4 套内置 LUT；`VOILUTSequence` 解析/应用；视图→伪彩菜单随文件重建 |
| P1-3 RAW 选项 | `lumen/core/raw.py`、`lumen/config.py`、`lumen/ui/settings_dialog.py`、`tests/test_raw_options.py` | `raw_demosaic`（AHD/DCB/VNG/PPG/LINEAR，非法回退 AHD）、`raw_half_size`；工具→RAW 解码选项对话框 |
| P1-4 直方图面板 | `lumen/core/histogram.py`、`lumen/ui/histogram.py`、`lumen/ui/info_panel.py`、`theme.py`、`tests/test_histogram.py` | 256 级计数（≤100 万抽样、RGB 整数亮度）；log1p 绘制；InfoPanel 顶部可折叠；载入/调窗实时刷新 |
| 文档/工具 | `README.md`、`doc/development-plan.md`、`doc/notes.md`（§9）、`tools/gui_probe.py` | 同步能力说明、路线图状态、新踩的坑；gui_probe 过滤 `.gitkeep` |

## 关键实现约定（供后续改动遵循）

1. **所有渲染入口都走 `MainWindow._render_current()` / `_render_opts()`**（伪彩、VOI LUT、调窗统一注入），不要在别处直接 `source.render()` 绕过。
2. **叠加层顶点存源图像素坐标**；`source_to_viewport` / `viewport_to_source` 是唯一映射入口。
3. **预读缓存失效条件**：换文件、调窗开始/结束、伪彩/VOI 切换、视口目标宽度变化，都调 `_invalidate_frame_cache()`（递增 epoch + 清队列/池 + 清缓存）。
4. **测量统计的内存边界**：`_measure_array()` 超过 `max_full_pixels` 只读 1024px 宽降采样原值并传 `source_scale`。
5. **设置新增四项**：`playback_fps`、`colormap`、`raw_demosaic`、`raw_half_size`（`Settings` 属性名与 JSON 键一致）。

## 已知边界 / 后续可做

- 伪彩只改显示，导出仍是灰度/窗语义（不做伪彩导出）。
- 直方图对伪彩图统计的是伪彩后 RGB 的亮度近似（非原始灰度分布）。
- 测量标注只在当前图内有效，换文件清空；未做标注导出/持久化。
- 播放时帧缓存按视口宽度渲染；切到 1:1 全分辨率后播放会回到视口分辨率（与现有手动翻帧 `keep_fit=True` 行为一致）。
- RAW 白平衡仍固定 `use_camera_wb=True`（M4 其余项不在本轮 P1 范围）。

详见 `doc/notes.md` §9（本轮新踩的坑与实测数据）。
