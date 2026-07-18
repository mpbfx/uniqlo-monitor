import uniqlo_monitor
import unittest
from unittest.mock import patch, MagicMock
import io
import sys
import json

class TestHybridUniqloMonitor(unittest.TestCase):
    def test_filter_matching(self):
        # 1. Keywords check
        uniqlo_monitor.KEYWORDS = ["防晒", "抗uv"]
        uniqlo_monitor.STYLE_CODES = []
        uniqlo_monitor.TARGET_SEX = []
        
        self.assertTrue(uniqlo_monitor.matches_filters("男士防晒外套", "462694", "男装"))
        self.assertTrue(uniqlo_monitor.matches_filters("抗UV连帽衫", "462694", "女装"))
        self.assertFalse(uniqlo_monitor.matches_filters("纯棉短袖", "462694", "男装"))
        
        # 2. Style code check
        uniqlo_monitor.KEYWORDS = []
        uniqlo_monitor.STYLE_CODES = ["462694"]
        uniqlo_monitor.TARGET_SEX = []
        
        self.assertTrue(uniqlo_monitor.matches_filters("纯棉短袖", "462694", "男装"))
        self.assertFalse(uniqlo_monitor.matches_filters("男士防晒外套", "475387", "男装"))

        # 3. Sex check
        uniqlo_monitor.KEYWORDS = []
        uniqlo_monitor.STYLE_CODES = []
        uniqlo_monitor.TARGET_SEX = ["男装", "男女通用"]
        
        self.assertTrue(uniqlo_monitor.matches_filters("圆领卫衣", "462694", "男装"))
        self.assertTrue(uniqlo_monitor.matches_filters("防晒服", "462694", "男装/女装男女通用"))
        self.assertFalse(uniqlo_monitor.matches_filters("雪纺衫", "462694", "女装"))

    @patch('uniqlo_monitor.trigger_alert')
    @patch('urllib.request.urlopen')
    def test_sku_stock_alert_triggering(self, mock_urlopen, mock_trigger):
        uniqlo_monitor.TARGET_SIZES = ["S", "M"]
        
        mock_response_details = MagicMock()
        mock_response_details.read.return_value = json.dumps({
            "success": True,
            "resp": [{
                "name": "防晒衣",
                "rows": [
                    {
                        "productId": "462694-000-003",
                        "style": "白色",
                        "size": "M"
                    },
                    {
                        "productId": "462694-000-004",
                        "style": "黑色",
                        "size": "L"
                    }
                ]
            }]
        }).encode('utf-8')
        
        mock_response_stock = MagicMock()
        mock_response_stock.read.return_value = json.dumps({
            "success": True,
            "resp": [{
                "totalStock": 10,
                "skuStocks": {
                    "462694-000-003": 5,
                    "462694-000-004": 2
                }
            }]
        }).encode('utf-8')
        
        mock_urlopen.return_value.__enter__.side_effect = [mock_response_details, mock_response_stock]
        
        uniqlo_monitor.previous_sku_stocks = {}
        uniqlo_monitor.check_dynamic_sku_stock("u00000000462694", "防晒衣")
        mock_trigger.assert_not_called()
        
        # Simulating stock drop to 0 for SKU -003
        uniqlo_monitor.previous_sku_stocks["462694-000-003"] = 0
        
        # Reset side_effect for next check
        mock_response_stock_new = MagicMock()
        mock_response_stock_new.read.return_value = json.dumps({
            "success": True,
            "resp": [{
                "totalStock": 5,
                "skuStocks": {
                    "462694-000-003": 3,
                    "462694-000-004": 2
                }
            }]
        }).encode('utf-8')
        mock_urlopen.return_value.__enter__.side_effect = [mock_response_details, mock_response_stock_new]
        
        uniqlo_monitor.check_dynamic_sku_stock("u00000000462694", "防晒衣")
        mock_trigger.assert_called_once_with("462694-000-003", "防晒衣", "M", "白色", 3)

    @patch('uniqlo_monitor.check_dynamic_sku_stock')
    @patch('uniqlo_monitor.get_product_details_from_cdn')
    def test_scan_cycle_transitions(self, mock_get_cdn, mock_check_sku):
        uniqlo_monitor.KEYWORDS = ["防晒"]
        uniqlo_monitor.STYLE_CODES = []
        uniqlo_monitor.TARGET_SEX = ["男装"]
        uniqlo_monitor.START_ID = 67280
        uniqlo_monitor.END_ID = 67280
        
        uniqlo_monitor.is_initial_run = False
        
        # 1. First scan: Mock SPU has stock (hasStock: Y), matching filters
        mock_get_cdn.return_value = {
            "name": "男士防晒连帽衫",
            "code": "462694",
            "productCode": "u0000000067280",
            "hasStock": "Y",
            "sex": "男装"
        }
        
        uniqlo_monitor.previous_spu_status = {}
        uniqlo_monitor.run_scan_cycle()
        
        mock_check_sku.assert_called_once_with("u0000000067280", "男士防晒连帽衫")
        mock_check_sku.reset_mock()
        
        # 2. Second scan: SPU hasStock remains "Y" (should NOT trigger dynamic check again)
        uniqlo_monitor.run_scan_cycle()
        mock_check_sku.assert_not_called()
        
        # 3. Third scan: SPU goes out of stock ("N")
        mock_get_cdn.return_value["hasStock"] = "N"
        uniqlo_monitor.run_scan_cycle()
        mock_check_sku.assert_not_called()
        self.assertEqual(uniqlo_monitor.previous_spu_status["u0000000067280"], "N")
        
        # 4. Fourth scan: SPU restocks to "Y" (should trigger dynamic check again!)
        mock_get_cdn.return_value["hasStock"] = "Y"
        uniqlo_monitor.run_scan_cycle()
        mock_check_sku.assert_called_once_with("u0000000067280", "男士防晒连帽衫")

if __name__ == '__main__':
    unittest.main()
