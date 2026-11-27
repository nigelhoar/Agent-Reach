import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import marketplace as m


def ali(cards):
    return "window._dida_config_._init_data_={data:" + json.dumps(
        {"root": {"fields": {"mods": {"itemList": {"content": cards}}}}}) + "};"


def temu(store):
    return "window.rawData = " + json.dumps({"store": store}) + ";"


class MarketplaceTests(unittest.TestCase):
    def setUp(self):
        m._cache.clear()
        m._next.clear()

    def test_ali_search_price_and_unknown_dispatch(self):
        rows = m.parse_ali_search(ali([{"productId": "1005001234567890",
              "title": {"displayTitle": "3000 LED multicolour"},
              "prices": {"salePrice": {"minPrice": "42.50", "currencyCode": "GBP"}}}]))
        self.assertEqual(rows[0]["price"], 42.5)
        self.assertIsNone(rows[0]["shipping"]["uk_dispatch_verified"])
        self.assertEqual(rows[0]["price_basis"], "listing_from_price")
        self.assertIsNone(rows[0]["stock"])

    def test_temu_price_and_local_flag_are_separate(self):
        rows = m.parse_temu_search(temu({"goodsList": [{"data": {"goodsId": "601099123456789",
            "title": "2000 LED lights", "priceInfo": {"price": 2999, "currency": "GBP"},
            "isLocalGoods": 1}}]}))
        self.assertEqual(rows[0]["price"], 29.99)
        self.assertTrue(rows[0]["shipping"]["local_warehouse_reported"])
        self.assertIsNone(rows[0]["shipping"]["uk_dispatch_verified"])

    def test_temu_detail_variant_stock(self):
        pid = "601099123456789"
        row = m.parse_temu_detail(temu({"goods": {"goodsId": pid, "goodsName": "Lights",
            "isOnsale": 1, "status": 1, "shipFromCountry": "GB"},
            "localInfo": {"currency": "GBP"}, "sku": [
                {"skuId": "12345678", "salePrice": 4299, "stockQuantity": 0, "isOnsale": 0,
                "specs": [{"specKey": "Colour", "specValue": "Multicolour"}]}]}), pid)
        self.assertEqual(row["variants"][0]["price"], 42.99)
        self.assertEqual(row["variants"][0]["stock"], 0)
        self.assertFalse(row["variants"][0]["available"])
        self.assertTrue(row["shipping"]["uk_dispatch_verified"])

    def test_block_not_empty_results(self):
        with self.assertRaisesRegex(m.MarketError, "access_blocked"):
            m.parse_temu_search(temu({"error": {"errorCode": 54001}}))
        with self.assertRaisesRegex(m.MarketError, "public_data_unavailable"):
            m.parse_ali_search("<html>Access denied</html>")
        self.assertEqual(m.parse_temu_search(temu({"hasSearchResults": False,
                                                   "contactInfo": {"x": 1}})), [])

    def test_strict_uk_filter_and_cache(self):
        page = ali([{"productId": "1005001234567890", "title": "Lights", "shipFromCountry": "GB"},
                    {"productId": "1005001234567891", "title": "Lights", "shipFromCountry": "CN"},
                    {"productId": "1005001234567892", "title": "Lights"}])
        with patch.object(m, "fetch_page", return_value=page) as fetch:
            result = m.search("cluster lights", "aliexpress", require_uk_dispatch=True)
            again = m.search("cluster lights", "aliexpress")
        self.assertEqual(len(result["results"][0]["items"]), 1)
        self.assertEqual(result["results"][0]["unverified_dispatch_count"], 2)
        self.assertEqual(len(again["results"][0]["items"]), 3)
        self.assertEqual(fetch.call_count, 1)

    def test_partial_results_and_no_fake_totals(self):
        def fetch(p, url):
            if p == "temu":
                raise m.MarketError("access_blocked")
            return ali([{"productId": "1005001234567890", "title": "Lights",
                         "prices": {"salePrice": {"minPrice": 40, "currencyCode": "GBP"}}}])
        with patch.object(m, "fetch_page", side_effect=fetch):
            result = m.compare("cluster lights")
        self.assertTrue(result["ok"])
        self.assertEqual(result["marketplace_status"][1]["status"], "access_blocked")
        self.assertEqual(result["verified_delivered_prices"], [])
        self.assertEqual(result["indicative_listing_prices_gbp"][0]["price"], 40)

    def test_url_guard(self):
        for url in ("http://www.temu.com/", "https://www.temu.com.evil.test/",
                    "https://127.0.0.1/", "https://user@www.temu.com/"):
            with self.assertRaises(m.MarketError):
                m.public_url("temu", url)
        with self.assertRaises(ValueError):
            m.detail("temu", "https://example.com")

    def test_ali_json_ld_is_partial(self):
        row = m.parse_ali_detail('<script type="application/ld+json">' + json.dumps(
            {"@type": "Product", "name": "Lights", "offers": {
             "@type": "AggregateOffer", "lowPrice": 3, "priceCurrency": "GBP"}}) + "</script>",
             "1005001234567890")
        self.assertTrue(row["partial"])
        self.assertEqual(row["price_basis"], "unverified_product_offer")
        self.assertIsNone(row["stock"])

    def test_no_fake_currency(self):
        row = m.parse_ali_search(ali([{"productId": "1005001234567890",
              "prices": {"salePrice": {"minPrice": 2}}}]))[0]
        self.assertIsNone(row["currency"])


if __name__ == "__main__":
    unittest.main()
