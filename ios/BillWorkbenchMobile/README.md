# 月末账单工作台 · iPhone 版（SwiftUI）

本目录是「月末账单工作台」的 iPhone 伴侣 App（可编辑）（SwiftUI，iOS 17+），仅供个人自用安装，不上架 App Store。

## 功能概览

- **总览**：月度净支出、已确认外快、余额宝收入、衣食住行环形图与占比列表（点击分类可钻取小类和明细）、每日支出趋势柱图。
- **清单**：按月查看明细，支持关键词搜索、全部/支出/收入切换、支出大类/小类筛选、收入分类筛选、微信/支付宝平台筛选，点击单条可看详情并编辑分类/备注、审核确认、软删除。
- **日历**：周日至周六月历热力图，点击任意一天在下方直接展开当天明细。
- **数据源**：内置由 `fixtures/` 生成的虚构示例数据（启动即可预览），也可绑定 iCloud Drive 中的真实同步快照文件。

## 为什么不用 Xcode 的 iCloud Capability？

免费 Apple ID（Personal Team）在 Xcode 中**不支持**开启 `iCloud` 能力（否则签名会报错 `Personal development teams do not support the iCloud capability`）。

因此本工程采用 **Mac 写入 iCloud Drive + iPhone 文件选择器与安全作用域书签（Security-Scoped Bookmark）** 方案：

1. **Mac 端**：每次数据变更后自动将同步快照原子写入（「导出」弹窗里也有手动「同步到 iCloud」兜底）：
   `~/Library/Mobile Documents/com~apple~CloudDocs/月末账单工作台/bill-workbench-sync.json`
2. **iPhone 端**：首次点击右上角数据源标签 →「从 iCloud Drive 选择同步文件」，选中 `iCloud Drive → 月末账单工作台 → bill-workbench-sync.json`。App 会保存安全书签，**之后每次打开或下拉刷新都会自动读取 iCloud 最新文件，无需重新选择**，且完全兼容免费 Apple ID 签名。

## 数据格式与未来回写预留

同步快照 `bill-workbench-sync.json`（`schema_version: 1`）中每条流水记录均预留：

- `id`：全局稳定的唯一标识（取自账单库 `dedup_fingerprint`）
- `updated_at` / `created_at`：UTC ISO-8601 时间戳
- `deleted`：软删除标记（默认 `false`）

iPhone 端编辑（改分类/备注、审核确认、软删除）会更新 `updated_at` 并写回同步文件；Mac 端打开/刷新时按 `id + updated_at` 双向合并，后修改的为准（Last-Write-Wins），软删除用 tombstone 保留。

---

## 用免费 Apple ID 签名安装到自己的 iPhone（7 天重签）

### 前置准备

- 从零 clone 后先在仓库根目录跑一次 `python3 scripts/prepare_icons.py`，把 `AppIcon.png` 从 `AppIcon.png.b64` 解码出来（图标以 base64 文本入库）

- Mac 已安装 Xcode（本机已验证 Xcode 可编译本工程）
- iPhone 为 iOS 17 或以上，准备数据线连接 Mac
- 一个普通 Apple ID（无需购买 $99/年 开发者计划）

### 首次安装步骤

1. **打开工程**
   双击打开 `ios/BillWorkbenchMobile/BillWorkbenchMobile.xcodeproj`。

2. **登录免费 Apple ID**
   在 Xcode 菜单栏点击 `Xcode → Settings → Accounts`，点左下角 `+` → `Apple ID`，登录你的 Apple 账号。

3. **配置签名（Signing & Capabilities）**
   - 在左侧导航栏点击最顶部的蓝色项目图标 `BillWorkbenchMobile`
   - 在 `TARGETS` 中选中 `BillWorkbenchMobile`
   - 切到 `Signing & Capabilities` 标签页
   - 勾选 `Automatically manage signing`
   - `Team` 下拉框选择 `你的名字 (Personal Team)`
   - 如果 `Bundle Identifier` 提示冲突，把 `local.krypton.billworkbench.ios` 改成带自己后缀的唯一标识（例如 `local.krypton.billworkbench.ios.myname`）
   - 注意：**不要**手动添加 `iCloud` capability，免费账号不支持该项

4. **开启 iPhone 开发者模式（仅首次需要）**
   - 用数据线将 iPhone 连接到 Mac，并在 iPhone 上点「信任此电脑」
   - 在 iPhone 上打开 `设置 → 隐私与安全性 → 开发者模式`，开启后按提示重启 iPhone

5. **编译安装到 iPhone**
   - 在 Xcode 顶部工具栏的设备选择器中选中你的 iPhone
   - 按 `Cmd + R`（或点击左上角运行按钮 `▶`）
   - 编译完成后 App 会自动安装到 iPhone 桌面（名称为「账单工作台」）

6. **信任开发者证书（仅首次需要）**
   - 首次在 iPhone 上点开「账单工作台」会提示「不受信任的开发者」
   - 打开 iPhone `设置 → 通用 → VPN 与设备管理`，点你的 Apple ID 证书 → 点击「信任」
   - 返回桌面即可正常打开使用

### 7 天到期后重签

免费 Apple ID 签名有效期为 **7 天**。到期后点开 App 会闪退或提示不可用：

1. 将 iPhone 连上 Mac（或同一局域网下已开启无线调试）
2. 打开 `BillWorkbenchMobile.xcodeproj`，按 `Cmd + R` 重新运行一次即可续期 7 天
3. **不会丢失已绑定的 iCloud 文件书签**（只要不手动卸载 App、不改 Bundle Identifier）

---

## 同步真实账单的步骤

1. 启动 Mac 版「月末账单工作台」（如果是已打包的 `.app`，需按根目录 README 重新执行一次 `npm run build:mac` 让 Mac 桌面包带上新的同步入口；直接运行 `.venv/bin/python -m app` 则立即可用）。
2. 在 Mac 端右上角点「导出」→ 在弹窗底部点「同步到 iCloud」。
3. 等待几秒让 iCloud Drive 完成同步，在 iPhone 打开「账单工作台」→ 点右上角「示例数据」→「从 iCloud Drive 选择同步文件」→ 选中 `iCloud Drive / 月末账单工作台 / bill-workbench-sync.json`。
4. 之后每次在 Mac 整理完账单点一次「同步到 iCloud」，iPhone 端下拉刷新即可看到最新数据。
