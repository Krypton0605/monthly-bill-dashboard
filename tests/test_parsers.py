import io
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.parsing import ParseError, parse_upload

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
WECHAT = FIXTURES / "wechat_2026-12_demo.xlsx"
ALIPAY = FIXTURES / "alipay_2026-12_demo.csv"
CLASSIC = FIXTURES / "alipay_classic_2026-11_demo.csv"


def test_wechat_fixture_matches_official_layout():
    result = parse_upload(WECHAT.name, WECHAT.read_bytes(), None)
    assert result.platform == "wechat"
    assert len(result.transactions) == 22
    by_order = {item.order_id: item for item in result.transactions}
    first = by_order["4200002612010001"]
    assert first.transacted_at == "2026-12-01 07:42:18"
    assert first.amount_cents == 950
    assert first.merchant == "青石包子铺（演示）"
    assert "演示用户甲" not in first.merchant
    phone = by_order["4200002612060001"]
    assert phone.direction == "out"
    assert phone.amount_cents == 4500
    assert phone.remark == "已优惠¥5.00"
    assert phone.tx_type == "商户消费"
    recharge = by_order["4200002612160001"]
    assert recharge.direction == "neutral"
    assert recharge.tx_type == "零钱充值"
    withdraw = by_order["4200002612170001"]
    assert withdraw.direction == "neutral"
    assert withdraw.remark == "手续费¥0.10"
    repay = by_order["4200002612180001"]
    assert repay.direction == "neutral"
    assert repay.merchant_order_id == "M2612180001"
    assert all(item.merchant != "微信支付账单明细" for item in result.transactions)


def test_alipay_fixture_skips_preamble_and_excludes_neutral():
    result = parse_upload(ALIPAY.name, ALIPAY.read_bytes(), None)
    assert result.platform == "alipay"
    assert result.layout == "alipay_app"
    assert len(result.transactions) == 15
    by_order = {item.order_id: item for item in result.transactions}
    breakfast = by_order["T202612010001"]
    assert breakfast.transacted_at == "2026-12-01 08:05:12"
    assert breakfast.amount_cents == 700
    assert breakfast.payment_method == "余额宝"
    assert breakfast.merchant_order_id == "MA202612010001"
    assert breakfast.platform_category == "餐饮美食"
    generic = by_order["T202612080001"]
    assert generic.platform_category == "消费"
    assert generic.direction == "out"
    neutral = by_order["T202612160001"]
    assert neutral.direction == "neutral"
    assert neutral.amount_cents == 5000
    huabei = by_order["T202612170001"]
    assert huabei.direction == "neutral"
    assert all("138****0000" not in item.merchant for item in result.transactions)
    assert all("特别提示" not in item.description for item in result.transactions)
    assert all("电子客户回单" not in item.merchant for item in result.transactions)


def test_alipay_classic_gbk_padding_and_footer():
    result = parse_upload(CLASSIC.name, CLASSIC.read_bytes(), None)
    assert result.layout == "alipay_classic"
    assert len(result.transactions) == 3
    drug = next(item for item in result.transactions if item.order_id == "202611030003")
    assert drug.merchant == "青石药店（演示）"
    assert drug.amount_cents == 1250
    assert drug.refunded_amount_cents == 250
    assert drug.transacted_at == "2026-11-03 08:12:08"
    assert all("导出时间" not in item.merchant for item in result.transactions)


def test_unpadded_slash_date_and_wrapped_amount_header():
    workbook = Workbook()
    cover = workbook.active
    cover.title = "封面"
    cover.append(["这不是明细"])
    sheet = workbook.create_sheet("明细")
    sheet.append(["微信支付账单明细"])
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额\n(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2018/6/1 09:10:36", "商户消费", "演示铺", "豆浆", "支出", 12.5, "零钱", "支付成功", "4200001816010001", "M1", "/"])
    sheet.append(["2018/6/2 10:00:00", "信用卡还款", "演示银行", "/", "支出", "¥88.00", "零钱", "支付成功", "4200001816020001", "", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = parse_upload("bill.xlsx", buffer.getvalue(), None)
    assert len(result.transactions) == 2
    assert result.transactions[0].transacted_at == "2018-06-01 09:10:36"
    assert result.transactions[0].amount_cents == 1250
    assert result.transactions[0].direction == "out"
    assert result.transactions[1].direction == "neutral"


def test_missing_direction_column():
    text = "交易时间,金额,交易订单号\n2026/12/1 10:00:00,1.00,123456789012\n"
    with pytest.raises(ParseError) as caught:
        parse_upload("bad.csv", text.encode("utf-8"), None)
    assert "收/支" in caught.value.message


def test_bad_encoding():
    with pytest.raises(ParseError) as caught:
        parse_upload("bad.csv", b"\x80\x80\x80\x80", None)
    assert "编码" in caught.value.message or "表头" in caught.value.message


def test_pdf_rejected():
    with pytest.raises(ParseError) as caught:
        parse_upload("proof.pdf", b"%PDF-1.4\nnot a bill", None)
    assert "PDF" in caught.value.message


def test_utf8_alipay_also_parses():
    text = (
        "特别提示\n"
        "充值提现、账户间转出或者个人往来收付款等不计入收入或者支出，记为不计收支。\n"
        "----------------------支付宝支付科技有限公司 电子客户回单----------------------\n"
        "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注\n"
        "2024/12/25 20:38:21,消费,演示店,,一笔演示,支出,3.50,余额宝,交易成功,T202412250001,MA1,\n"
    )
    result = parse_upload("utf8.csv", text.encode("utf-8"), None)
    assert result.transactions[0].transacted_at == "2024-12-25 20:38:21"
    assert result.transactions[0].amount_cents == 350
    assert result.transactions[0].platform_category == "消费"

def test_alipay_gbk_real_style_preamble_and_bujizhishou():
    body = (
        "支付宝交易记录明细查询\n"
        "账号:[138****0000]\n"
        "起始时间:[2026-12-01 00:00:00] 终止时间:[2026-12-31 23:59:59]\n"
        "导出时间:[2026-12-20 09:30:00]\n"
        "----------------------支付宝（中国）网络技术有限公司 电子客户回单----------------------\n"
        "交易时间,交易分类,交易对方,对方账号,商品说明,收/支,金额,收/付款方式,交易状态,交易订单号,商家订单号,备注\n"
        "2026/12/25 20:38:21,消费,演示便利店,,一笔演示,支出,3.50,余额宝,交易成功,2026122500001001,MA1,\n"
        "2026/12/26 09:00:00,转账,余额宝,,转入余额宝,不计收支,100.00,余额,交易成功,2026122600001002,,\n"
        "导出时间:[2026-12-20 09:30:00]\n"
        "本文件为虚构演示\n"
    )
    result = parse_upload("alipay_gbk.csv", body.encode("gbk"), None)
    assert result.platform == "alipay"
    assert len(result.transactions) == 2
    assert result.transactions[0].amount_cents == 350
    assert result.transactions[0].direction == "out"
    assert result.transactions[1].direction == "neutral"
    assert result.transactions[1].amount_cents == 10000


def test_wechat_slash_direction_and_yen_amount_match_official_sample():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "明细"
    sheet.append(["微信支付账单明细"])
    sheet.append(["微信昵称：[演示用户]"])
    sheet.append(["注：1.充值/提现/理财通购买/零钱通存取/信用卡还款等交易，将计入中性交易"])
    sheet.append(["----------------------微信支付账单明细列表--------------------"])
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2018/6/1 09:10:36", "商户消费", "话费充值", "50元手机话费", "支出", "¥45.00", "零钱", "支付成功", "1000395010120180600001", "/", "已优惠¥5.00"])
    sheet.append(["2018/6/1 12:06:00", "零钱充值", "零钱充值", "/", "/", "¥150.00", "工商银行(1234)", "充值完成", "100005000120180600002", "/", "/"])
    sheet.append(["2018/6/1 12:06:16", "信用卡还款", "演示银行", "/", "/", "¥1000.00", "零钱", "支付成功", "100005000120180600003", "/", "/"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = parse_upload("wechat_official.xlsx", buffer.getvalue(), None)
    assert len(result.transactions) == 3
    assert result.transactions[0].amount_cents == 4500
    assert result.transactions[0].direction == "out"
    assert result.transactions[0].remark == "已优惠¥5.00"
    assert result.transactions[1].direction == "neutral"
    assert result.transactions[2].direction == "neutral"


def test_alipay_saved_as_xlsx_still_parses():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["特别提示：充值提现记为不计收支"])
    sheet.append(["交易时间", "交易分类", "交易对方", "对方账号", "商品说明", "收/支", "金额", "收/付款方式", "交易状态", "交易订单号", "商家订单号", "备注"])
    sheet.append(["2026-12-01 08:05:12", "餐饮美食", "演示豆浆", "", "豆浆", "支出", "7.00", "余额宝", "交易成功", "T202612019999", "MA9", ""])
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = parse_upload("converted.xlsx", buffer.getvalue(), None)
    assert result.platform == "alipay"
    assert result.layout == "alipay_app"
    assert result.transactions[0].amount_cents == 700


def test_encrypted_zip_wrong_and_right_password():
    archive = (FIXTURES / "alipay_2026-12_demo.zip").read_bytes()
    with pytest.raises(ParseError) as wrong:
        parse_upload("bill.zip", archive, "000000")
    assert "密码" in wrong.value.message

    with pytest.raises(ParseError) as missing:
        parse_upload("bill.zip", archive, None)
    assert "密码" in missing.value.message or "解压" in missing.value.message

    result = parse_upload("bill.zip", archive, "135790")
    assert result.platform == "alipay"
    assert len(result.transactions) == 15


def test_empty_zip_and_non_bill_zip(tmp_path):
    import zipfile

    empty = io.BytesIO()
    with zipfile.ZipFile(empty, "w") as archive:
        pass
    with pytest.raises(ParseError) as caught:
        parse_upload("empty.zip", empty.getvalue(), None)
    assert "空" in caught.value.message

    junk = io.BytesIO()
    with zipfile.ZipFile(junk, "w") as archive:
        archive.writestr("readme.txt", "not a bill")
    with pytest.raises(ParseError) as caught2:
        parse_upload("junk.zip", junk.getvalue(), None)
    assert ".xlsx" in caught2.value.message or ".csv" in caught2.value.message


def test_wechat_payee_remark_does_not_truncate_following_rows():
    """商品说明含「收款方备注:」时，后面的交易必须全部导入，不能只留下前面几条。"""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "明细"
    sheet.append(["微信支付账单明细"])
    sheet.append(["微信昵称：[演示用户]"])
    sheet.append(["注：1.充值/提现/理财通购买/零钱通存取/信用卡还款等交易，将计入中性交易"])
    sheet.append(["----------------------微信支付账单明细列表--------------------"])
    sheet.append(["交易时间", "交易类型", "交易对方", "商品", "收/支", "金额(元)", "支付方式", "当前状态", "交易单号", "商户单号", "备注"])
    sheet.append(["2026/11/01 10:00:00", "商户消费", "演示早餐店", "豆浆", "支出", "¥8.00", "零钱", "支付成功", "4200002611010001", "M1", "/"])
    sheet.append(["2026/11/01 12:00:00", "转账", "演示好友", "收款方备注:今晚AA", "支出", "¥20.00", "零钱", "支付成功", "4200002611010002", "/", "/"])
    sheet.append(["2026/11/02 08:00:00", "商户消费", "演示水果店", "苹果", "支出", "¥15.00", "零钱", "支付成功", "4200002611020001", "M2", "/"])
    sheet.append(["2026/11/02 18:00:00", "商户消费", "演示超市", "日用品", "支出", "¥30.00", "零钱", "支付成功", "4200002611020002", "M3", "/"])
    sheet.append(["导出时间:[2026-12-06 15:00:00]"])
    sheet.append(["注：本明细仅供个人对账使用"])
    buffer = io.BytesIO()
    workbook.save(buffer)
    result = parse_upload("wechat_remark.xlsx", buffer.getvalue(), None)
    assert len(result.transactions) == 4
    assert [item.order_id for item in result.transactions] == [
        "4200002611010001",
        "4200002611010002",
        "4200002611020001",
        "4200002611020002",
    ]
    assert "收款方备注:" in result.transactions[1].description
