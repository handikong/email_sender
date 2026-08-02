# MACD 抄底扫描器

这是一个本地 Web 扫描系统，用于扫描标普 500、纳斯达克 100 和自选股中的富途 MACD 抄底信号。

系统会计算零轴下金叉、零轴下第二次金叉、金叉底背、乾坤线上穿零轴等信号，并按 50 至 90 分给出确认等级。每天的扫描结果会保存到本地 SQLite，首页只展示最近一次扫描的已保存结果。

## 功能

- 标普 500、纳斯达克 100、自选股统一扫描，使用 8 线程并发获取日线。
- 北京时间每周一至周五 08:00 自动扫描全部股票池。
- 有命中时发送邮件；无命中时不发送。
- 网页支持自选股增删、查看今日命中、查询单只股票历史信号和固定持有期回测。
- 所有行情缓存、扫描批次和邮件设置均保存在 `data/scanner.db`。

## 本机运行

```bash
cd /root/code/email_sender
python3 app.py
```

浏览器打开 `http://127.0.0.1:8787`。

## Linux 一键部署

部署目录已经固定为：`/root/code/email_sender`。

进入该目录后，使用 root 执行：

```bash
cd /root/code/email_sender
bash install_linux_service.sh
```

脚本会完成以下工作：

1. 创建项目私有 `.venv`，安装 `requirements.txt` 中的 Python 依赖并校验代码语法。
2. 初始化本地 SQLite 数据库，并将权限限制为仅 root 可读写。
3. 首次部署时交互式录入 SMTP 邮件配置，授权码不会写入 shell 历史。
4. 写入 `systemd` 服务，设置开机自动启动，并立即启动服务。

部署完成后可使用：

```bash
systemctl status macd-dip-scanner
journalctl -u macd-dip-scanner -f
systemctl restart macd-dip-scanner
```

网页只监听 `127.0.0.1:8787`。远程访问建议使用 SSH 隧道或配置带认证的 Nginx 反向代理，不建议直接暴露端口。

## 配置邮件

如需修改 QQ 邮箱或其他 SMTP 配置，执行：

```bash
cd /root/code/email_sender
./.venv/bin/python configure_email.py
systemctl restart macd-dip-scanner
```

邮件密码不会进入源码、网页接口或日志，只保存在 `data/scanner.db`。该文件已被 Git 忽略；迁移服务器前请单独备份，且不要将其上传至仓库。

## 注意事项

- 第一次使用时，在网页中点击“刷新指数名单”，获取最新标普 500 和纳斯达克 100 成分股。
- 全池扫描会请求数百只股票的公开日线数据，完成时间取决于网络和 Yahoo Finance 的限流情况。
- 指标采用标准递归 EMA。与富途逐日对照时，需使用相同股票、日线周期和复权方式；数据源和 EMA 预热差异可能带来轻微偏差。
- 可通过环境变量 `DAILY_SCAN_TIME=HH:MM` 修改每日扫描时间；留空可关闭自动扫描。
- Python 3.9 及以上直接使用标准库时区模块；Python 3.8 会自动安装并使用 `backports.zoneinfo`。
