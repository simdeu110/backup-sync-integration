# Monitor Hub + Glyphscape 集成项目状态

最后更新：2026-12-17

## 当前仓库范围

本仓库目前只负责 Monitor Hub 与 Glyphscape 的源码整合、自动化构建和版本发布。Bt-Safe-Backup 已从本仓库移除，继续由独立仓库维护。

## 正式发布

- 当前正式版本：`v1.6.0`
- Release：https://github.com/simdeu110/backup-sync-integration/releases/tag/v1.6.0
- GitHub Actions 运行编号：`50015238554`
- 构建结果：成功
- v1.6.0 发布提交：`9e5ef1b`

## 发布资产

| 文件 | 说明 |
|---|---|
| `monitor-hub-x86_64-unknown-linux-musl` | Linux x86_64 可执行文件 |
| `monitor-hub-aarch64-unknown-linux-musl` | Linux ARM64 可执行文件 |
| `glyphscape-theme.tar.gz` | Glyphscape 主题包 |
| `install-hub.sh` | 安装脚本 |
| `sha256sums.txt` | SHA256 校验文件 |

## 自动化构建结果

v1.6.0 的 GitHub Actions 工作流已成功完成：

- Rust 格式检查、Clippy 检查及测试。
- Monitor Hub 管理界面的检查、测试和构建。
- Glyphscape 主题检查、测试和打包。
- Shell 脚本检查。
- Linux x86_64 musl 构建。
- Linux ARM64 musl 二进制二样代结果。
- SHA256 校验文件生成、发布资产上传及 GitHub Release 创建。

ARM64 构建固定使用 Cross CLI `0.2.5`，并在 `Cross.toml` 中锁定 `ghcr.io/cross-rs/aarch64-unknown-linux-musl:0.2.5` 的 SHA256 digest，避免 `edge` 标签变化影响重复构建。

## 本次源码修订（尚未发布）

- 集成构建工作流使用只读 `contents: read` 权限并关闭 checkout 凭据持久化；只有独立的标签发布任务拥有 `contents: write`。
- 安装器对 `--site` 限制字符集，并验证端口格式及 1–65535 范围，避免不安全内容写入 systemd 单元。
- CSRF 防护优先使用 `Sec-Fetch-Site`；缺失时回退到 `Origin` 与 `Host` 比对。带会话 Cookie、但缺少这两类来源信号的请求会被拒绝。旧浏览器/代理回退路径要求反向代理保留正确的 `Host`。
- Cross CLI 固定为 `0.2.5`，ARM64 musl 镜像同时固定版本标签和镜像 digest。

以上修订仅在源码副本中完成，尚未推送 GitHub，也未创建新 Release；需要通过 CI 完整构建后再发布。

## 仓库目录

- `Monitor-Hub/`：Monitor Hub 源码及安装脚本。
- `Glyphscape/`：Glyphscape 主题源码。
- `.github/workflows/`：自动化检查、构建和发布工作流。
- `README.md`：仓库介绍、安装方式及文档入口。

## 发布与部署说明

工作流支持 `main` 分支推送、`v*` 标签、按配置路径触发的 Pull Request，以及手动运行。

v1.6.0 的自动化构建和 GitHub Release 已成功完成。这不代表该版本已经部署到生产服务器。生产部署应单独安排，并在操作前备份程序、主题和数据库。

## 后续维护

- 后续修改以 `main` 分支最新源码为基础。
- 发布新版本前确认 CI 全部通过，并检查 Release 资产及 SHA256 文件。
- 不覆盖已经发布的版本 Tag 或 Release；修复使用新的版本号发布。
- Bt-Safe-Backup 继续在独立仓库维护，不重新加入本仓库。
