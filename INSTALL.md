# 月末账单工作台 · 安装说明

数据只存在你自己的设备和 iCloud 里，不上传服务器。

下载地址：[GitHub Releases](https://github.com/Krypton0605/monthly-bill-dashboard/releases)

## Mac 版（macOS 13.0 或以上）

1. 在 Release 下载 `BillWorkbench-macOS.zip`
2. 解压，把「月末账单工作台.app」拖到「应用程序」
3. 第一次打开如果被系统拦：右键点 app → 打开 → 再点打开
4. 数据存在 `~/Library/Application Support/local.krypton.billworkbench/`

## iPhone 版（自己编译，需要 iOS 17 或以上）

1. 下载 `BillWorkbenchMobile-iOS-source.zip` 并解压
2. 用 Xcode 打开里面的工程
3. iPhone 上先开开发者模式：设置 → 隐私与安全性 → 开发者模式，打开后重启
4. 选你自己的 Apple ID 签名（免费账号即可），连上 iPhone 点运行
5. 第一次打开如果提示不受信任：设置 → 通用 → VPN 与设备管理，信任你的开发者证书
6. 免费签名 7 天过期，过期后重新运行一次即可。只要不卸载 app、不改 Bundle Identifier，数据不丢
7. 同步是双向的：Mac 自动把数据写到 iCloud Drive，iPhone 选那个文件读取；手机上改分类、备注或删除也会写回 iCloud，Mac 打开或刷新时合并

## Android 版

1. 在 Release 下载 APK 文件，点开安装
2. 手机可能会反复弹安全警告，这是自己编译的 app 没上架应用商店的正常提示，不影响使用，选「继续安装」
3. 数据存在手机本地，不和 Mac/iPhone 同步

## 说明

- Mac 和 iPhone 之间靠 iCloud 文件同步，不是实时同步，改完等一会儿再在另一端看
- Android 版数据只存在手机本地，不和 Mac/iPhone 同步
- 账单数据不会上传到 GitHub 或任何服务器
