# Bitget via GitHub Actions

密钥不进仓库文件，只进 GitHub 的 Actions Secrets。
签名和下单发生在 GitHub 的 runner 内部，触发者看不到密钥。

## 你要做的设置（只做一次）

1. 建一个**私有**仓库，不要加任何协作者。
2. 把本目录的 `bitget_local.py` 和 `.github/workflows/bitget.yml`
   提交到仓库（这两个文件里没有任何密钥）。
3. 仓库 Settings → Secrets and variables → Actions → New repository secret，
   依次添加三个 secret，值由你自己粘贴，不要发给任何人：
   - `BITGET_API_KEY`
   - `BITGET_SECRET_KEY`
   - `BITGET_PASSPHRASE`
4. 先用 Bitget **模拟盘** API Key，不要开提现权限。

## 使用

仓库 Actions 页 → Bitget → Run workflow：
先选 `assets` + demo 验证只读，再选 `place-order-dry` 预演下单，
最后才用 `place-order` 并在 confirm 里填 `DEMO`（实盘填 `LIVE`）。

## 风险须知

- 谁能修改 workflow，谁就能把 secrets 偷走。仓库保持私有、无协作者，
  并开启 main 分支保护。
- GitHub runner 出口 IP 不固定，Bitget API Key 没法绑定 IP 白名单，
  密钥保护比本地运行弱一层。
- 日志脱敏不保证百分百，脚本已做到不打印密钥和请求头，
  不要自行在 workflow 里 echo 任何 secret。
- 适合手动/低频交易，不适合高频策略。
