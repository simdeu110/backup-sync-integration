# Monitor Hub + Glyphscape 集成发布项目

本仓库用于整合 **Monitor Hub 监控中心** 与 **Glyphscape 公共状态页主题**，提供统一的源码管理、自动化构建和 GitHub Release 发布。

项目通过 GitHub Actions 自动完成 Linux 平台编译、主题打包、安装脚本整理及 SHA256 校验文件生成。

## 项目组成

- **Monitor Hub**：自托管服务器监控中心，包含 Hub 服务、API 和管理界面。
- **Glyphscape**：适用于 Monitor Hub 的公共状态页主题。
- **Linux 发布程序**：支持 x86_64 和 ARM64 架构。
- **安装脚本**：提供统一的安装入口。
- **SHA256 校验文件**：用于验证发布文件的完整性。

## 最新版本

当前正式发布版本：**v1.6.0**

[查看 GitHub Releases](https://github.com/simdeu110/backup-sync-integration/releases)

### 发布文件

| 文件 | 说明 |
|---|---|
| `monitor-hub-x86_64-unknown-linux-musl` | Linux x86_64 版本 |
| `monitor-hub-aarch64-unknown-linux-musl` | Linux ARM64 版本 |
| `glyphscape-theme.tar.gz` | Glyphscape 主题安装包 |
| `install-hub.sh` | 安装脚本 |
| `sha256sums.txt` | SHA256 校验文件 |

## 快速安装

下载最新安装脚本：

```bash
curl -fsSL https://github.com/simdeu110/backup-sync-integration/releases/latest/download/install-hub.sh -o install-hub.sh
chmod +x install-hub.sh
sudo ./install-hub.sh
```

安装脚本支持 Linux x86_64 和 ARM64 架构。在交互式终端中，可以根据提示选择安装操作。

## Glyphscape 主题

Glyphscape 是本项目集成的 Monitor Hub 公共状态页主题。

[查看主题说明](Glyphscape/README.md)

## 自动化构建与发布

GitHub Actions 自动执行以下任务：

- Rust 格式检查、Clippy 检查及单元测试。
- Monitor Hub 管理界面的代码检查、测试和构建。
- Glyphscape 主题检查、测试和打包。
- Shell 脚本检查。
- Linux x86_64 和 ARM64 双架构交叉编译。
- 生成 SHA256 校验文件并创建 GitHub Release。

推送符合版本规则的 Git Tag（例如 `v1.6.0`）即可触发正式版本发布流程。

## 相关文档

- [Monitor Hub 使用说明](Monitor-Hub/README.md)
- [Glyphscape 主题说明](Glyphscape/README.md)
- [版本发布记录](https://github.com/simdeu110/backup-sync-integration/releases)

## 项目仓库

[simdeu110/backup-sync-integration](https://github.com/simdeu110/backup-sync-integration)

本仓库专注于 Monitor Hub 与 Glyphscape 的集成构建和版本发布。
