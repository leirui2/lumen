# Lumen 文档

项目内部的开发文档。面向"要改这个仓库的人"，不是用户手册——用户手册是根目录的 [README.md](../README.md)。

| 文档 | 什么时候读 |
|---|---|
| [development-plan.md](development-plan.md) | 接手项目、排期、决定下一步做什么、发版前对照 |
| [notes.md](notes.md) | **改任何代码之前**。踩过的坑、为什么这么写、哪条测试锁着它 |

## 一句话现状

Lumen 是一个 Windows 桌面看图器，一个窗口里同时处理 **DICOM 序列 / 相机 RAW / 常见位图**，核心约束是**大图不炸内存**。
当前版本 **v0.1.0.20**，174 个测试通过，三平台自动构建 + 推送自动发布已跑通。

## 读完文档该建立的三个直觉

1. **内存胜负手在解码策略，不在语言。** 选 Python + PySide6 是量化后的结论：比 Qt C++ 多 15–20MB 常驻，但一张 27Mpx 图全量解码就是 100MB 级——差一个数量级。详见 [development-plan.md](development-plan.md) 第 1 节。
2. **所有像素访问必须带 `target_w`。** 任何"先把整图读进来再说"的写法都会在 3072² 的工业 DR 图上立刻暴露。
3. **这个项目里每一个 `# 注意` 注释背后都有一次真实故障。** [notes.md](notes.md) 里每条都能追到具体现象和实测数字。

## 目录约定

```
doc/                 本文档目录
lumen/core/          纯逻辑层，不依赖 Qt Widgets（可单测、可被 CLI 复用）
lumen/ui/            Qt 界面层，只做呈现与交互
tools/               开发期脚本（样本生成、内存探针、截图探针、版本注入）
tests/               174 个用例，pytest
packaging/windows/   Inno Setup 安装包脚本
.github/workflows/   ci / build / release
```

**分层纪律**：`core/` 不许 import `ui/`，也不许 import `PySide6.QtWidgets`；只有 `convert.py` 用 `QtGui`（QImage 是像素容器，不算界面）。这条是 `tests/test_syntax_gate.py` 之外的口头约定，改动时请守住。
