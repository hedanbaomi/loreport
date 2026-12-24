# 下载、安装和更新幕间

只想加入战役时，直接打开主持发来的站点即可。自己开站，请从 [GitHub Releases 的最新版](https://github.com/hedanbaomi/loreport/releases/latest) 下载一个附件。包里只有运行服务、提供网页和生成 AI 客户端所需的文件，不含测试、开发资料或任何站点的数据库。

| 设备 | 选择的附件 | 运行条件 |
| --- | --- | --- |
| Windows x64 | [Loreport-Windows-x64.zip](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Windows-x64.zip) | 自带 Python 和依赖，完整解压后双击启动 |
| Linux x86-64 | [Loreport-Linux-x64.tar.gz](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Linux-x64.tar.gz) | 自带运行环境，使用 glibc 2.28 或更新版本。可用 `uname -m` 和 `getconf GNU_LIBC_VERSION` 确认 |
| macOS、其他 Linux、Docker | [Loreport-Server.tar.gz](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Server.tar.gz) | 需要 Python 3.11+ 和 venv，或 Docker Compose v2。首次运行或构建需联网获取依赖 |

Linux ARM、macOS 和 Alpine 请勿使用 Linux x64 离线包。轻量包的原生安装需要当前平台有兼容的 Pillow 二进制包，遇到兼容性问题可选 Docker。Windows 和 Linux 的离线包可以离线开站，拉取更新、同步官方公告和使用在线 AI 仍需网络。

## 第一次启动

把压缩包解到**独立、可写**的目录。不要解压到现有源码、旧安装目录或正在运行的服务上。

### Windows

1. 在资源管理器中选择「全部解压」，例如解压到 `D:\Games`。
2. 进入 `Loreport`，双击 `Start.cmd`。浏览器会自动打开 [本机首页](http://127.0.0.1:18765/)。控制台需要保持打开。
3. 要停服，点一下控制台，按 Ctrl+C。在该目录的 PowerShell 中还可以运行 `.\loreport.cmd start --port 18766` 更换端口。

### Linux 离线版

```sh
tar -xzf Loreport-Linux-x64.tar.gz
cd Loreport
./loreport start
```

### 轻量包

```sh
tar -xzf Loreport-Server.tar.gz
cd Loreport
./loreport start
```

轻量包把依赖放在本目录下的 `envs` 中。提示缺少 venv 或 ensurepip 时，请安装当前 Python 对应的 venv 组件。Linux x64 用户也可以改用离线版。

### Docker Compose

使用同一个轻量包，解压后在 `Loreport` 目录执行以下命令。Docker 与原生运行方式使用不同的数据位置，选一种即可。

```sh
./loreport docker up -d --build --wait
./loreport docker ps
./loreport docker logs --tail 30 app
```

默认只在主机的 `127.0.0.1:18765` 提供服务。需要其他端口时，在解压目录创建 `.env` 文件，填入 `LOREPORT_PORT=18766`，再运行一次启动命令。还可设置 `LOREPORT_BIND`、`BYOH_SECURE_COOKIE`、`BYOH_TRUST_PROXY`。公网访问前先读[反向代理与 HTTPS 配置](../README.md#公网部署)。用 `./loreport docker stop` 停服。**不要执行 `down -v`**，它会移除存档所在的数据卷。

## 管理员和更新提醒

首次建站后，在服务器本机另开终端。在解压目录中按实际安装方式运行，一次只需选一行。把「站长」换成自己的账号名。创建时终端会提示输入口令，若已有管理员，只需运行右侧的绑定命令。

| 运行方式 | 创建首个管理员 | 绑定网页提醒 |
| --- | --- | --- |
| Windows | `.\loreport.cmd admin create 站长` | `.\loreport.cmd admin deployer 站长` |
| Linux / macOS | `./loreport admin create 站长` | `./loreport admin deployer 站长` |
| Docker | `./loreport docker exec app python -m admin create 站长` | `./loreport docker exec app python -m admin deployer 站长` |

登录指定账号，在「站点管理 → 总览 → 部署更新」查看安装版本、正式版说明和匹配的下载链接。其他管理员、成员和访客不会收到这条提醒。绑定、更换和解除接收人的规则见[管理手册](handbook.md#部署更新提醒)。

## 更新已安装的站点

发布包只比较 GitHub 最新正式版的数字版本号，跳过草稿和预发行版。网页只做提醒和下载，不替你停止服务或安装程序。想更新时，选空闲时段并先备份。使用 `check` 只检查版本，`version` 查看当前程序版本，`verify` 校验本机运行文件。

| 运行方式 | 操作 |
| --- | --- |
| Windows | 在控制台按 Ctrl+C 停服。双击 `Update.cmd`，看到更新完成后双击 `Start.cmd` |
| Linux 或 macOS 原生运行 | 停服后运行 `./loreport update`，成功后运行 `./loreport start` |
| Docker | 按下方说明备份并停服。执行 `./loreport update`，随后用 `./loreport docker up -d --build --wait` 重建并启动 |

更新命令从 [GitHub 正式版接口](https://docs.github.com/en/rest/releases/releases#get-the-latest-release) 取得与当前平台同名的附件信息。下载后先核对长度和 SHA-256，再检查文件清单和版本，成功后才切换 `CURRENT`。同一版本不会重复安装，不会自动降级。没有合适 Python 的 Docker 主机可以用现有 Docker 引擎运行更新命令，它会使用 `python:3.13-slim` 执行本地工具。

如果执行的是 Git 克隆、源码 ZIP 或自己从源码构建的镜像，仍按 `main` 提交检测更新，继续用原来的源码合并和构建流程。请保留自己的修改并先核对差异。更新器发现程序目录中存在改动时会停止，请勿通过删除版本标记或校验文件来强行更新。游戏中的自定义规则、角色卡、地图属于存档，无需改动程序目录。

### 无法从部署机访问 GitHub 时

可以从另一台电脑下载同平台的新版附件和 `SHA256SUMS`，核对摘要后传到部署机。原生安装请先停服并备份，把新版解压到**全新目录**，复制旧安装的 `data` 目录和自己的启动配置，确认账号、战役正常再保留新入口。不要把旧程序文件或虚拟环境覆盖到新版。使用 Docker 的站点请保持原项目名和原命名卷，先在独立环境验证镜像可以构建。若已修改程序源码，请按源码流程更新。

### 备份与中断恢复

- **原生安装**默认使用 `data/byoh.sqlite3`。可随时运行 `./loreport backup` 或 `.\loreport.cmd backup` 进行 SQLite 在线备份。更新器会在切换前自动备份默认库，快照通过完整性检查后才以 `.sqlite3` 结尾。若中断留下 `.partial` 文件，请勿用它恢复数据。
- **Docker**使用项目的命名卷，独立于本机 `data`。请保留原目录名和 Compose 项目名。在服务运行时执行 `./loreport docker-backup`，通过完整性检查的 SQLite 快照会保存在宿主机的 `backups/` 下。将备份妥善保存在其他磁盘，再用 `./loreport docker stop` 停服。
- **自定义数据库**和各台设备上的 AI 配置、人格、记忆需另行备份。数据库备份不包含本机部署者绑定。迁移主机时请在目标站重新绑定。
- **切换前失败**时，旧版入口保持有效。处理网络、磁盘空间或文件权限问题后可重试。不要清空 `data` 或覆盖安装根目录。
- **切换后需要回退**时，先停服并备份最新库。旧程序保留在 `versions` 中。新版本若迁移了库结构，旧程序可能无法直接读取。先用备份副本核对版本兼容性，再决定恢复方案。

## 校验和构建

每版都会提供 [SHA256SUMS](https://github.com/hedanbaomi/loreport/releases/latest/download/SHA256SUMS)。Windows 可用 `Get-FileHash .\Loreport-Windows-x64.zip -Algorithm SHA256`，Linux 用 `sha256sum Loreport-Linux-x64.tar.gz`，macOS 用 `shasum -a 256 Loreport-Server.tar.gz`，将结果与同名条目比对。

维护者从干净的 Git 检出构建。完整构建使用 Python 3.14+ 读取上游 Zstandard 许可归档。构建器按提交读取 Docker 运行清单和网页文件，不打包本机数据库、Git 历史、测试或未跟踪文件。

```sh
python tools/pack_release.py --ref HEAD --tag v0.1.0 --output ../loreport-v0.1.0
```

将示例标签替换为新的 `v主版本.次版本.修订号`，保持三个附件名固定。用 `--cache` 指定下载缓存，用 `--server-only` 只生成轻量包。完整构建校验 [CPython 嵌入式发行版](https://www.python.org/downloads/release/python-31411/)、[Linux 独立运行环境](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215)、[Pillow](https://pypi.org/project/pillow/13.0.0/) 与 [h11](https://pypi.org/project/h11/0.16.0/) 的固定摘要。每个包的 `versions/<标签>/SOURCE.txt` 记录对应源码，离线版另附运行时许可及下载来源。

发布前用同一个提交核对标签、三个附件和 SHA256SUMS。先上传到草稿，确认三种安装方式可以启动、校验和升级，再将其设为最新正式版。
