# OhMyZZZ 国服读取器

本目录用于把锁定版本的 [Treageer/zzz-drive-exporter](https://github.com/Treageer/zzz-drive-exporter) 构建成 OhMyZZZ 独立发布的 Windows 读取器。这里保存构建、打包脚本和源码锁，不保存一份修改过的上游 Rust 源码。

读取器负责提供国服库存输入，OhMyZZZ 负责启动、更新、校验和读取结果。玩家仍只配置 OhMyZZZ，不需要手工部署另一个插件。

## 玩家：在插件里更新，无需手动安装

1. 等正在运行的读取器结束。
2. 打开 **OhMyZZZ → 设置 → 运行设置**，点「更新规则」。国服账号会同时检查独立读取器的新版本。
3. 更新包通过 GitHub 公布的 SHA-256 和包内清单校验后，下次点「打开读取器」时生效，不需要解压 ZIP 或替换 EXE。

更新失败会保留当前可用版本；当前安装损坏时会尝试保留的上一版，再回退到插件内置锁定的上游版本。已有读取器运行时不会替换它。

首次使用、登录顺序和库存载入方式见[网络读取](../docs/network-reader.md)，插件安装见[玩家快速开始](../README.md#玩家快速开始)。

## 构建环境

独立构建需要：

- Windows x64 / MSVC 构建环境；
- Python 3.11 或更高；
- Git、`rustup`，以及下载锁定源码和 Rust 工具链所需的网络。

[`lock.json`](lock.json) 是唯一构建锁，记录：

- 上游仓库、标签、不可变提交、Cargo 包名和版本；
- 上游许可证标识；
- Rust 版本、`rustc` 提交和编译目标。

当前锁定上游 `zzz-drive-exporter` **0.2.1**（标签 `v0.2.1`，提交 `b5da8ffa51e02b5c71ee97fd282ecf7ebe4c4de6`），Rust **1.91.1**，目标 `x86_64-pc-windows-msvc`。升级时同时更新标签、完整提交、包版本和编译器信息；构建会核对 Cargo 清单、`Cargo.lock` 和实际编译器，不会改用上游最新分支。

## 独立构建

从**仓库根目录**运行，例如构建 1.0.0：

```bash
python cn_reader/build.py --tag cn-reader-v1.0.0 --work-dir <新建工作目录> --output-dir dist/cn-reader
```

`--work-dir` 必须是不存在的目录，避免混入旧源码或旧构建产物。脚本按锁定的提交检出源码，使用锁定工具链执行相当于以下的发布构建，再自动打包：

```bash
cargo build --release --locked --target x86_64-pc-windows-msvc
```

输出两个文件：

```text
dist/cn-reader/ohmyzzz-cn-reader-1.0.0-windows-x86_64.zip
dist/cn-reader/ohmyzzz-cn-reader-1.0.0-source.zip
```

## ZIP、源码与许可证

同一个读取器 Release 必须同时提供程序包和对应源码包：

- **程序 ZIP**是扁平目录，只含 `zzz-drive-exporter.exe`、`LICENSE.txt`、`THIRD_PARTY_NOTICES.md`、`SOURCE.txt` 和 `manifest.json`。
- `manifest.json` 记录读取器版本及程序包内各文件的 SHA-256；打包脚本会重新打开 ZIP 核对文件集合和哈希。
- `SOURCE.txt` 记录上游项目、标签、完整源码提交、编译器和对应源码包链接。
- **源码 ZIP**是锁定上游提交的完整 Git archive，含 `Cargo.toml`、`Cargo.lock`、`LICENSE` 和源码；构建不修改上游源文件。

读取器程序及对应源码包采用 **AGPL-3.0-only**。发布程序包时必须保留许可证、第三方声明和完整对应源码，不能只发布 EXE 或程序 ZIP。OhMyZZZ 插件自身的 [GPL-3.0](../LICENSE) 与读取器许可证分别说明。

## 验证

从仓库根目录运行读取器发布管理冒烟：

```bash
python scripts/cn_reader_release_smoke.py
```

它使用临时目录和替代下载源，检查正式版本选择、SHA-256、ZIP 文件集合、清单、运行中拒更新、保留上一版和损坏回退。**它不编译读取器、不访问网络、不启动游戏，也不是实机登录验证。** 实际登录验收只按[玩家需求与验收记录](../docs/player-requirements.md)中明确记录的结果报告。

## 版本标签与发布拆分

| 项目 | 标签 | 工作流 | 主要资产 |
| --- | --- | --- | --- |
| OhMyZZZ 插件 | `manager-vX.Y.Z` | [`release.yml`](../.github/workflows/release.yml) | `OhMyZZZ-X.Y.Z.zip` 与 SHA-256 |
| 国服读取器 | `cn-reader-vX.Y.Z` | [`cn-reader-release.yml`](../.github/workflows/cn-reader-release.yml) | Windows 程序 ZIP 与对应源码 ZIP |

两套版本号独立演进，不要求同步。推送 `cn-reader-vX.Y.Z` 标签会触发 Windows 构建，并把两个 ZIP 作为同一个独立读取器 Release 的资产；插件更新只负责发现、校验和选择这些版本。插件版本说明见[插件开发文档](../drive_disc_manager/README.md#发布边界)。
