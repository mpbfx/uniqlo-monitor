import urllib.request
import json
import time
import sys
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

try:
    import winsound
except ImportError:
    winsound = None

# ==================== 用户配置区域 ====================
# 1. 扫描与过滤配置
# 扫描的 goodsId 范围（60000 到 76000 覆盖绝大部分优衣库在线商品）
START_ID = 60000
END_ID = 76000

# 并发扫描的线程数（建议 20-50 之间，CDN 具有高并发承载力）
MAX_WORKERS = 40

# 每轮全量扫描之间的间隔时间（秒，设置为 600 秒 = 10 分钟）
INTERVAL = 600

# 关键字过滤列表（不区分大小写，设为空列表 [] 则全量监控商场内所有商品是否有货！）
KEYWORDS = []

# 指定监控的 6 位商品货号（设为空列表 [] 则全量监控符合条件的任意商品）
STYLE_CODES = []

# 性别筛选过滤（设为 ["男装", "男女通用"] 专门监控男装和男女通用的款式，设为 [] 则不限）
TARGET_SEX = ["男装", "男女通用"]

# 尺码筛选过滤（设为 ["S", "M"] 专门监控 S、M 码，设为 [] 则不限）
TARGET_SIZES = ["S", "M"]

# 2. 通知渠道配置
# A. 微信推送（支持 Server酱）
SERVER_CHAN_KEY = ""  # 填写您的 Server酱 SendKey，为空则关闭此渠道

# B. Bark 推送（适用于 iOS 客户端）
BARK_URL = ""  # 填写您的 Bark 推送链接，为空则关闭此渠道
# ====================================================

# 线程锁，保护字典状态的读写，绝不在此锁内执行任何网络请求
lock = threading.Lock()

# 记录上一次扫描的 SPU 整体有货状态 {productCode: "Y" 或 "N"}
previous_spu_status = {}

# 记录上一次查询 of SKU 库存状态 {sku_id: qty}
previous_sku_stocks = {}

# 全局状态：指示当前是否为系统刚启动的第一轮“建档”扫描。
# 第一轮只建立在售商品库基准，不发起动态 SKU 库存请求，防 WAF 限制（如 HTTP 567）
is_initial_run = True

def safe_print(msg):
    """
    终端输出字符安全适配，防止 Windows GBK 命令行打印 ® 或特殊字符时产生 UnicodeEncodeError 崩溃。
    """
    try:
        print(msg)
    except UnicodeEncodeError:
        try:
            enc = sys.stdout.encoding or 'gbk'
            print(msg.encode(enc, errors='replace').decode(enc))
        except Exception:
            try:
                print(msg.encode('ascii', errors='backslashreplace').decode('ascii'))
            except Exception:
                pass

def trigger_alert(sku_id, name, size, color, stock_qty):
    message_title = "[优衣库补货提醒]"
    message_body = f"商品：{name}\n规格：{color} | {size}\nSKU：{sku_id}\n库存已补货，当前库存：{stock_qty}！"
    
    safe_print("\n" + "="*40)
    safe_print(f"ALERT: {message_title}")
    safe_print(message_body)
    safe_print("="*40 + "\n")
    
    # 1. 本地蜂鸣声提醒
    if winsound:
        try:
            for _ in range(3):
                winsound.Beep(1000, 500)
                time.sleep(0.1)
        except Exception as e:
            pass
            
    # 2. Server酱推送
    if SERVER_CHAN_KEY:
        try:
            url = f"https://sctapi.ftqq.com/{SERVER_CHAN_KEY}.send"
            payload = {
                "title": message_title,
                "desp": message_body
            }
            data = urllib.parse.urlencode(payload).encode('utf-8')
            req = urllib.request.Request(url, data=data, method="POST")
            urllib.request.urlopen(req)
            safe_print("[推送] Server酱通知发送成功")
        except Exception as e:
            safe_print(f"[推送错误] Server酱发送失败: {e}")
            
    # 3. Bark 推送
    if BARK_URL:
        try:
            base_url = BARK_URL.rstrip('/')
            title_encoded = urllib.parse.quote(message_title)
            body_encoded = urllib.parse.quote(message_body)
            url = f"{base_url}/{title_encoded}/{body_encoded}"
            req = urllib.request.Request(url, method="GET")
            urllib.request.urlopen(req)
            safe_print("[推送] Bark通知发送成功")
        except Exception as e:
            safe_print(f"[推送错误] Bark发送失败: {e}")

def matches_filters(name, style_code, sex):
    """
    根据关键字、指定款式货号及性别过滤商品
    """
    if STYLE_CODES:
        if style_code in STYLE_CODES:
            return True
        return False
        
    # 性别过滤判断
    if TARGET_SEX:
        gender_match = any(gender in sex for gender in TARGET_SEX)
        if not gender_match:
            return False
            
    if not KEYWORDS:
        return True
        
    name_lower = name.lower()
    for kw in KEYWORDS:
        if kw.lower() in name_lower:
            return True
    return False

def get_product_details_from_cdn(goods_id):
    """
    从 CDN 静态文件中抓取商品详情
    """
    numeric_str = f"{goods_id:013d}"
    product_code = f"u{numeric_str}"
    url = f"https://www.uniqlo.cn/data/products/prodInfo/zh_CN/{product_code}.json"
    
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            res_json = json.loads(response.read().decode('utf-8'))
            return res_json
    except Exception as e:
        pass
    return None

def check_dynamic_sku_stock(product_code, spu_name):
    """
    首先调用 dynamic SPU 详情接口加载颜色尺码映射，然后调用动态 POST 接口确认商品具体的规格库存
    """
    global previous_sku_stocks
    
    # 1. 动态加载 SKU 规格映射
    url_details = f"https://d.uniqlo.cn/m/product/i/product/spu/h5/query/{product_code}/zh_CN"
    headers_details = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://servicewechat.com/wx38b8c272f305b96d/290/page-frame.html"
    }
    sku_mapping = {}
    try:
        req = urllib.request.Request(url_details, headers=headers_details)
        with urllib.request.urlopen(req, timeout=5) as response:
            res_json = json.loads(response.read().decode('utf-8'))
            if res_json.get('success'):
                resp = res_json.get('resp', [{}])[0] if isinstance(res_json.get('resp'), list) else res_json.get('resp', {})
                rows = resp.get('rows', [])
                for row in rows:
                    p_id = row.get('productId')
                    color = row.get('style', '未知颜色')
                    size = row.get('size', '未知尺码')
                    sku_mapping[p_id] = {"color": color, "size": size}
    except Exception as e:
        safe_print(f"   [获取规格异常]: {e}")

    # 2. 调用动态库存接口查询库存
    url_stock = "https://d.uniqlo.cn/m/stock/stock/query/zh_CN"
    payload = {
        "productCode": product_code,
        "distribution": "EXPRESS",
        "type": "DETAIL"
    }
    referer = "https://servicewechat.com/wx38b8c272f305b96d/290/page-frame.html"
    headers_stock = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Content-Type": "application/json",
        "Referer": referer,
    }
    
    try:
        data = json.dumps(payload).encode('utf-8')
        req = urllib.request.Request(url_stock, data=data, headers=headers_stock, method="POST")
        with urllib.request.urlopen(req, timeout=5) as response:
            res_json = json.loads(response.read().decode('utf-8'))
            if res_json.get('success'):
                resp = res_json.get('resp', [{}])[0]
                sku_stocks = resp.get('skuStocks', {})
                
                with lock:
                    for sku_id, stock_qty in sku_stocks.items():
                        info = sku_mapping.get(sku_id, {"color": "未知颜色", "size": "未知尺码"})
                        color_name = info["color"]
                        size_name = info["size"]
                        
                        # 尺码过滤逻辑
                        if TARGET_SIZES:
                            size_upper = size_name.upper()
                            size_match = False
                            for ts in TARGET_SIZES:
                                ts_upper = ts.upper()
                                if size_upper == ts_upper or f"({ts_upper})" in size_upper or size_upper.endswith(ts_upper):
                                    size_match = True
                                    break
                            if not size_match:
                                continue
                                
                        if stock_qty > 0:
                            if sku_id in previous_sku_stocks:
                                prev_qty = previous_sku_stocks[sku_id]
                                if prev_qty == 0:
                                    trigger_alert(sku_id, spu_name, size_name, color_name, stock_qty)
                            else:
                                safe_print(f"   [-] 发现现货 -> [{color_name} | {size_name}] 现有库存: {stock_qty}")
                                
                        previous_sku_stocks[sku_id] = stock_qty
            else:
                safe_print(f"   [动态接口失败] 获取 {product_code} 详情失败: {res_json.get('msgCode')}")
    except Exception as e:
        safe_print(f"   [动态接口网络异常] 确认 SKU 库存失败: {e}")

def scan_single_id(goods_id):
    """
    单商品静态抓取任务单元（线程池调用）
    """
    global previous_spu_status, is_initial_run
    product_data = get_product_details_from_cdn(goods_id)
    if not product_data:
        return None
        
    name = product_data.get('name', '未命名')
    style_code = product_data.get('code', '')
    product_code = product_data.get('productCode', '')
    has_stock = (product_data.get('hasStock', 'N')).upper() == "Y"
    sex = product_data.get('sex', '')
    
    # 过滤判断
    if matches_filters(name, style_code, sex):
        # 1. 快速读取上一次状态，释放锁
        with lock:
            prev_status = previous_spu_status.get(product_code, "N")
            
        # 2. 如果满足补货触发条件，在锁外执行动态 API 请求，避免阻塞其它线程
        if has_stock:
            # 只有在非第一轮初始化时，并且以前是无货，当前变有货，才触发动态接口查询和报警
            if prev_status == "N" and not is_initial_run:
                safe_print(f"[*] 发现目标有货 -> [ID: {goods_id}][货号: {style_code}] {name} ({sex})")
                check_dynamic_sku_stock(product_code, name)
            elif is_initial_run:
                # 第一轮仅建档，控制台以简略信息输出
                safe_print(f"   [初始状态] 在售有货商品: [ID: {goods_id}][货号: {style_code}] {name} ({sex})")
                
            with lock:
                previous_spu_status[product_code] = "Y"
        else:
            with lock:
                previous_spu_status[product_code] = "N"
        return {"id": goods_id, "name": name, "code": style_code, "has_stock": has_stock}
    return None

def run_scan_cycle():
    """
    多线程执行一轮静态 SPU 扫描
    """
    global is_initial_run
    safe_print(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 开始新一轮全量高并发扫描 (goodsId: {START_ID} - {END_ID})...")
    
    found_count = 0
    match_count = 0
    
    # 使用 ThreadPoolExecutor 并发发起静态请求
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(scan_single_id, gid): gid for gid in range(START_ID, END_ID + 1)}
        
        for future in as_completed(futures):
            try:
                res = future.result()
                if res:
                    found_count += 1
                    match_count += 1
            except Exception as e:
                # 捕获单个商品爬取中的所有异常，确保单个商品请求失败不拖累整个大循环
                safe_print(f"   [线程执行异常]: {e}")
                
    safe_print(f"本轮扫描完成：共扫描并发现 {found_count} 个有效商品，匹配您的筛选规则有 {match_count} 个。")
    
    # 扫描完成一次后，将 is_initial_run 设为 False，开始正式补货状态监控
    if is_initial_run:
        is_initial_run = False
        safe_print(">> 第一轮系统建档初始化完成，正式进入无货->有货补货监听状态...")

def main():
    safe_print("*"*60)
    safe_print("      优衣库全商城防风控智能补货监控提醒系统 (多线程版)")
    safe_print("*"*60)
    safe_print(f"静态扫描范围：goodsId {START_ID} -> {END_ID}")
    safe_print(f"并发线程数量：{MAX_WORKERS}")
    safe_print(f"关键字过滤器：{KEYWORDS if KEYWORDS else '全部商品监控'}")
    safe_print(f"货号过滤器  ：{STYLE_CODES if STYLE_CODES else '未启用'}")
    safe_print(f"性别过滤条件：{TARGET_SEX if TARGET_SEX else '未限制'}")
    safe_print(f"尺码过滤条件：{TARGET_SIZES if TARGET_SIZES else '未限制'}")
    safe_print(f"轮询周期间隔：{INTERVAL} 秒")
    safe_print("*"*60)
    
    while True:
        try:
            start_time = time.time()
            run_scan_cycle()
            duration = time.time() - start_time
            safe_print(f"本轮扫描总耗时: {duration:.2f} 秒。")
        except KeyboardInterrupt:
            safe_print("\n程序已被用户中止。")
            sys.exit(0)
        except Exception as e:
            safe_print(f"\n[轮询中遇到未预料错误]: {e}")
            
        safe_print(f"等待下一次全量扫描 ({INTERVAL} 秒后)...")
        time.sleep(INTERVAL)

if __name__ == "__main__":
    main()
