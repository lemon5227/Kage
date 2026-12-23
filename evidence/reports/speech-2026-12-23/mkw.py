import asyncio,edge_tts,json
W=[("en-US-GuyNeural","Hey Kage."),("en-US-JennyNeural","Hey Kage."),("en-US-AriaNeural","Hey cage."),("en-GB-RyanNeural","Hey cage."),("en-US-AndrewMultilingualNeural","Hey cage, 今天天气怎么样？"),("en-US-AvaMultilingualNeural","Hey cage, 帮我打开微信。"),("zh-CN-YunxiNeural","嘿，cage，今天天气如何？"),("zh-CN-XiaoyiNeural","嘿，凯奇，今天天气如何？"),("zh-CN-YunjianNeural","嘿 cage。"),("zh-CN-YunxiNeural","Hey cage。"),("zh-CN-YunyangNeural","cage，今天天气怎么样？"),("zh-CN-XiaoyiNeural","嘿，K 哥。"),("ja-JP-KeitaNeural","ヘイ、カゲ。"),("en-US-AvaMultilingualNeural","嘿 Kage，明天会下雨吗？")]
N=["可以看看今天的新闻吗","这个卡片怎么用","喝杯咖啡吧","黑咖啡还是拿铁","看看外面下雨了没有","你好，请问几点关门","开机之后等一会儿","他跟我说K歌去不去","嘿，你在干嘛呢","把这一页打印出来","Hey guys, what's up","嘿，哥哥你回来啦","喂，听得到吗","你好可爱啊","the page is loading","改天我们一起吃饭"]
async def one(f,v,t,s):
    async with s: await edge_tts.Communicate(t,v).save(f)
async def main():
    s=asyncio.Semaphore(8); V=["zh-CN-YunxiNeural","zh-CN-XiaoyiNeural"]
    await asyncio.gather(*[one(f'wake/p{i:02d}.mp3',v,t,s) for i,(v,t) in enumerate(W)],*[one(f'wake/n{i:02d}_{k}.mp3',v,t,s) for i,t in enumerate(N) for k,v in enumerate(V)])
    json.dump({'p':[t for _,t in W],'n':N},open('wake/t.json','w'),ensure_ascii=False)
asyncio.run(main())
