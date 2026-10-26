from aiohttp import web
async def h(r): return web.json_response({"jsonrpc":"2.0","id":-1,"result":{"code":0}})
app=web.Application(); app.router.add_get("/broadcast_tx_async",h)
web.run_app(app,host="127.0.0.1",port=29998,print=None)
