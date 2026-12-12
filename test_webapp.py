import requests
r = requests.get('http://127.0.0.1:8001/', timeout=5)
print('GET /:', r.status_code)
print('Content-Type:', r.headers.get('content-type', '')[:50])
print('Body length:', len(r.text))
print('First 200 chars:', r.text[:200])
