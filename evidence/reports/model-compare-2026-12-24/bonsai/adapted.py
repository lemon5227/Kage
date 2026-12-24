"""Run an evaluation script with adapted prompts, without touching the app: ADAPT=1 python adapted.py script args."""
import os,runpy,sys
sys.path.insert(0,'.')
if os.environ.get('ADAPT')=='1':
    from core import intent,prompt_builder
    prompt_builder.RULES+='''
- 算数、数数、排序、挑选都自己做，再用 fs_write 把结果写进文件；不要为这些运行命令。
- 给了文件的完整路径就直接用 doc_read 读，不要先列文件夹。
- 没有工具成功的结果，就不要说“好了”“已经”或“我帮你……了”；该动手就先调用工具。
- 【】和 [系统：…] 里的话是说给你听的，不要写进文件。'''
    intent.LOCAL_PROMPT+='''
说“查一下”“查查”“搜一下”的是 L，不是 K。
抱怨声音、亮度、正在放的歌，或要电脑安静，是想让你调电脑，是 L，不是 K 也不是 A。
问自己的证件、身体、家人、习惯（“我的证件到时候还能用吗”“这个适合我吃吗”）是 L，不是 A 也不是 J。'''
s=sys.argv[1]; sys.argv=sys.argv[1:]; runpy.run_path(s,run_name='__main__')
