# arch_config

受 `fish_config` 启发的 **Arch Linux 图形化 Web 配置中心**。在终端输入 `arch_config` 即可启动零依赖本地服务并自动打开现代玻璃拟态（Glassmorphism）网页界面，实时在终端输出运行日志，关闭浏览器页面或按下 `Ctrl+C` 时自动安全退出。

## 核心特性

- **像 `fish_config` 一样顺手**：
  - 纯 Python 标准库实现，零第三方依赖，秒级启动。
  - 随机一次性会话 Token + 仅绑定 `127.0.0.1` + `Origin` 校验。
  - 通过 **SSE 实时连接 + `pagehide/beforeunload` Beacon** 自动检测浏览器标签页关闭（带 2.5s 刷新重连宽限），结合终端 `Ctrl+C` 信号捕获实现优雅退出。
- **全面覆盖 Arch Linux 常用配置**：
  1. **系统概览**：主机、内核、CPU/内存占用、已安装官方/AUR/孤立包统计、Pacman 缓存大小、异常服务检测。
  2. **软件源镜像 (`/etc/pacman.d/mirrorlist`)**：内置清华 TUNA、中科大 USTC、北外 BFSU、南大 NJU、上交 SJTUG、阿里云、腾讯云、华为云及 Arch 官方 GeoMirror/Fastly 预设；支持**并发 HTTPS 实时测速**、按延迟排序、一键保留最快 3 个、自定义镜像与优先级调序。
  3. **Pacman 配置 (`/etc/pacman.conf`)**：保留原文件注释排版，可视化开关 `Color`、`ILoveCandy`（吃豆人彩蛋）、`VerbosePkgLists`、`CheckSpace`、`ParallelDownloads` 滑块、`IgnorePkg`、官方仓库 (`multilib` 等) 以及一键配置 **ArchLinuxCN** 仓库。
  4. **Makepkg 与编译 (`/etc/makepkg.conf`)**：自动识别 CPU 核心数一键设置 `MAKEFLAGS`、开关 `BUILDENV` / `OPTIONS`（如关闭 `debug` 避免 AUR 生成调试包）、调整 `PKGEXT` 封装压缩格式。
  5. **区域与时间**：修改主机名 (`/etc/hostname`)、`timedatectl` 时区与 NTP 自动校时、搜索勾选 `/etc/locale.gen`（可选自动执行 `locale-gen`）、`/etc/locale.conf` 与 `/etc/vconsole.conf`。
  6. **内核与引导**：查看已安装内核与 GRUB / systemd-boot 状态，可视化调整 `/etc/mkinitcpio.conf` 的 `MODULES`、`HOOKS` 顺序与压缩算法（可选自动执行 `mkinitcpio -P`）。
  7. **服务与维护**：检索与启停/自启管理 `systemd` 服务；一键刷新源数据库、清理旧包缓存、清理孤立包、重建 initramfs。
  8. **安全 Diff、自动备份与实时日志**：每次写入前均展示 Unified Diff 预览、自动保存时间戳快照（支持一键回滚），非 root 运行时通过 Polkit (`pkexec`) 弹窗提权，并提供可复制的等效 `sudo` 手动命令与演练模式（`--dry-run`）。

## 安装与使用

### 方式一：一键软链接安装（推荐，无需虚拟环境）

```bash
chmod +x install.sh
./install.sh
```

随后在任意终端直接运行：

```bash
arch_config
```

### 方式二：直接运行

```bash
./bin/arch_config
# 或者
python3 -m arch_config
```

### 常用命令行参数

```bash
arch_config --help
arch_config --dry-run          # 演练模式：所有写入仅生成 Diff 与手动命令，不改磁盘
arch_config --port 8765        # 指定监听端口（默认自动分配空闲端口）
arch_config --no-browser       # 仅启动服务并打印 URL，不自动打开浏览器
arch_config --no-auto-exit     # 关闭浏览器页面后保持运行，仅通过 Ctrl+C 退出
```
