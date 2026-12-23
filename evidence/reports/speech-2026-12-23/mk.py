import asyncio,edge_tts,json
T=["今天天气怎么样","明天上海会下雨吗","打开备忘录","帮我查一下曹操说最新视频","把亮度调高一点","给文件传输助手发你好","提醒我下午三点半开会","今天有什么日程","帮我在B站找最新的游戏视频","打开Google Chrome","Python怎么读取一个JSON文件","音量调到百分之三十","最近有没有新邮件","把下载文件夹里的截图整理一下","你觉得我今天穿什么好",
"Hey Kage","Hey Kage，今天天气怎么样","嘿 Kage，打开微信","Kage，现在几点了","你好 Kage，帮我放首歌"]
V=["zh-CN-YunxiNeural","zh-CN-XiaoyiNeural","zh-CN-YunjianNeural"]
async def one(i,v,s):
    async with s: await edge_tts.Communicate(T[i],V[v],rate=["+0%","+15%","-5%"][v]).save(f"set/{i:02d}_{v}.mp3")
async def main():
    s=asyncio.Semaphore(8); await asyncio.gather(*[one(i,v,s) for i in range(len(T)) for v in range(3)])
    json.dump(T,open('set/t.json','w'),ensure_ascii=False)
asyncio.run(main())
