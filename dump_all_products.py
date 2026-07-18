import urllib.request
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

START_ID = 60000
END_ID = 76000
MAX_WORKERS = 50

products = []
lock = threading.Lock()

def fetch_product_info(goods_id):
    numeric_str = f"{goods_id:013d}"
    product_code = f"u{numeric_str}"
    url = f"https://www.uniqlo.cn/data/products/prodInfo/zh_CN/{product_code}.json"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            res = json.loads(response.read().decode('utf-8'))
            name = res.get('name', '未命名')
            style_code = res.get('code', '')
            sex = res.get('sex', '')
            has_stock = (res.get('hasStock', 'N')).upper() == "Y"
            
            with lock:
                products.append({
                    "goodsId": goods_id,
                    "styleCode": style_code,
                    "name": name,
                    "sex": sex,
                    "hasStock": has_stock,
                    "cdnUrl": url
                })
    except Exception:
        pass

def main():
    print(f"Starting crawl of all products from {START_ID} to {END_ID}...")
    start_time = time.time()
    
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(fetch_product_info, gid): gid for gid in range(START_ID, END_ID + 1)}
        for future in as_completed(futures):
            pass
            
    print(f"Crawl complete in {time.time() - start_time:.2f} seconds.")
    print(f"Found {len(products)} active products.")
    
    # Sort products by goodsId
    products.sort(key=lambda x: x["goodsId"])
    
    output_path = "crawled_products.json"
    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(products, f, indent=2, ensure_ascii=False)
        
    print(f"Saved crawled products data to {output_path}")

if __name__ == "__main__":
    main()
