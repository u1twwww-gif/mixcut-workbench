"""Selectable ASS caption styles and local, rule-matched color emoji stickers."""
from __future__ import annotations

import html
import json
import math
import re
import unicodedata
from collections import defaultdict
from pathlib import Path
from speech_timing import estimated_words

ROOT = Path(__file__).resolve().parent

STYLES = [
    {'id':'progressive','name':'逐词显色','description':'白字逐词变黄，跟随旁白节奏','sample':'Honestly I use this every day'},
    {'id':'whitebox','name':'白底黑字','description':'白色圆角底板，黑字居中','sample':'Make it yours!'},
    {'id':'yellowbox','name':'黄底黑字','description':'亮黄色块，黑字居中','sample':'Make it yours!'},
    {'id':'classic','name':'经典描边','description':'白字黑边，干净易读','sample':'Make every moment count'},
    {'id':'pop','name':'奶油弹跳','description':'奶油黄大字，轻弹入场','sample':'This gift made my day!'},
    {'id':'neon','name':'霓虹紫光','description':'紫色柔光，白字渐入','sample':'A little magic, every day'},
    {'id':'comic','name':'漫画重点','description':'粗描边、轻倾斜、关键词亮色','sample':'Seriously? That is amazing!'},
    {'id':'gold','name':'黑金字幕条','description':'半透明黑底，金色字幕','sample':'Small details. Big difference.'},
    {'id':'mint','name':'薄荷卡拉OK','description':'逐字填色，按整句时长均分','sample':'Make it yours today'},
]
STYLE_IDS = {item['id'] for item in STYLES}

# Match phrases/whole English words, or Chinese substrings. Unknown text has no emoji.
EMOJIS = [
 ('gift','🎁','礼物','1f381','gift,present,surprise gift,birthday,礼物,送礼,生日'),
 ('money','💰','省钱','1f4b0','save money,save big,save more,saving,savings,money,budget,affordable,discount,deal,bargain,sale,price,省钱,便宜,折扣,优惠,划算,价格'),
 ('love','❤️','喜欢','2764','love,loving,favorite,adore,heart,喜欢,爱你,最爱,心动'),
 ('wow','😲','惊喜','1f632','wow,amazing,incredible,unbelievable,surprised,surprise,惊喜,惊呆,神奇,没想到'),
 ('laugh','😂','好笑','1f602','funny,laugh,laughing,hilarious,lol,搞笑,笑死,哈哈,爆笑'),
 ('happy','😍','开心','1f60d','happy,delighted,gorgeous,beautiful,开心,幸福,好看,漂亮'),
 ('party','🎉','庆祝','1f389','celebrate,celebration,congratulations,party,congrats,庆祝,恭喜,派对'),
 ('fire','🔥','热门','1f525','hot,viral,trending,bestseller,best seller,fire,爆款,火爆,热门,热卖'),
 ('sparkles','✨','闪亮','2728','magic,magical,sparkle,sparkling,shine,glow,shiny,闪亮,发光,魔法,亮眼,精致'),
 ('shop','🛍️','购物','1f6cd','shop,shopping,haul,checkout,buy,cart,购物,下单,买买买,购物车'),
 ('sleep','😴','睡眠','1f634','sleep,sleeping,bedtime,tired,rest,睡觉,睡眠,困了,疲惫,休息'),
 ('coffee','☕','咖啡','2615','coffee,cafe,espresso,latte,morning brew,咖啡,拿铁,早咖'),
 ('home','🏠','居家','1f3e0','home,house,cozy,room,家里,居家,房间,温馨'),
 ('food','😋','美食','1f60b','delicious,tasty,yummy,food,snack,eat,美味,好吃,美食,零食'),
 ('strong','💪','运动','1f4aa','workout,fitness,strong,gym,exercise,muscle,健身,运动,肌肉,力量'),
 ('time','⏰','时间','23f0','time,minutes,seconds,deadline,hurry,时间,分钟,秒钟,赶快'),
 ('idea','💡','灵感','1f4a1','idea,tip,tips,hack,smart,clever,灵感,技巧,秘诀,聪明'),
 ('win','🏆','成功','1f3c6','winner,win,winning,champion,success,成功,冠军,赢了,胜利'),
 ('target','🎯','目标','1f3af','goal,target,focus,目标,精准,专注'),
 ('fast','⚡','快速','26a1','fast,quick,instant,speed,快速,迅速,闪电,立刻'),
 ('music','🎵','音乐','1f3b5','music,song,singing,melody,dance,音乐,歌曲,唱歌,跳舞'),
 ('phone','📱','手机','1f4f1','phone,smartphone,mobile,手机,数码'),
 ('beauty','💄','美妆','1f484','makeup,lipstick,beauty,skincare,美妆,口红,护肤'),
 ('fashion','👗','穿搭','1f457','dress,outfit,fashion,style,wear,裙子,穿搭,时尚,服装'),
 ('travel','✈️','旅行','2708','travel,flight,vacation,trip,旅行,旅游,度假,出发'),
 ('dog','🐶','狗狗','1f436','dog,puppy,狗狗,小狗'),
 ('cat','🐱','猫咪','1f431','cat,kitten,猫咪,小猫'),
 ('book','📚','学习','1f4da','book,books,read,reading,study,learn,书本,读书,学习'),
 ('nature','🌱','自然','1f331','eco,green,nature,plant,sustainable,环保,自然,植物,绿色'),
 ('check','✅','完成','2705','done,ready,perfect,approved,完成,搞定,完美,通过'),
 ('no','❌','拒绝','274c','wrong,fail,failed,stop,错误,失败,拒绝,停止'),
 ('cool','😎','酷','1f60e','cool,awesome,chill,帅气,酷炫,太酷'),
 ('thumb','👍','点赞','1f44d','recommend,recommended,thumbs up,点赞,推荐,真棒'),
]
CATALOG = {identity: {'id':identity,'emoji':emoji,'label':label,'code':code,
                       'keywords':[word.strip() for word in words.split(',')],
                       'url':f'/emoji/{identity}.png'} for identity,emoji,label,code,words in EMOJIS}


def validate_caption_config(config):
    result = {}
    for name, choices, default in [('subtitle_style',STYLE_IDS,'progressive'),
                                   ('emoji_mode',('off','auto','fixed'),'off'),
                                   ('emoji_fixed',CATALOG,'sparkles'),
                                   ('emoji_position',('above','corner'),'above'),
                                   ('subtitle_position',('bottom','lower'),'bottom')]:
        value = config.get(name,default)
        if value not in choices:
            raise ValueError(f'{name} 字幕设置无效。')
        result[name] = value
    try:
        size = float(config.get('emoji_size',72))
    except (TypeError,ValueError):
        raise ValueError('Emoji 大小无效。')
    if not math.isfinite(size) or not 40 <= size <= 112 or size != int(size):
        raise ValueError('Emoji 大小须为 40–112 的整数。')
    result['emoji_size'] = int(size)
    overrides = config.get('emoji_overrides',{})
    if not isinstance(overrides,dict) or len(overrides)>2000:
        raise ValueError('逐句 Emoji 设置格式错误。')
    for key,value in overrides.items():
        if not isinstance(key,str) or not key.isdecimal() or int(key)>=5000 or value not in (*CATALOG,'none'):
            raise ValueError('逐句 Emoji 设置包含无效值。')
    result['emoji_overrides'] = dict(overrides)
    return result


def parse_srt(text):
    text = text.replace('\r\n','\n').replace('\r','\n')
    stamp = r'(\d{2}):(\d{2}):(\d{2})[,.](\d{3})'
    pattern = re.compile(r'^'+stamp+r'\s*-->\s*'+stamp+r'[^\n]*\n',re.M)
    matches = list(pattern.finditer(text))
    cues = []
    for index,match in enumerate(matches):
        end = matches[index+1].start() if index+1<len(matches) else len(text)
        content = text[match.end():end].strip()
        # Remove the next block's numeric sequence line, not digit text in this cue.
        if index+1<len(matches):
            content = re.sub(r'\n\s*\n\d+\s*$','',content).strip()
            content = re.sub(r'\n\d+\s*$','',content).strip()
        content = html.unescape(re.sub(r'<[^>]*>','',content))
        content = re.sub(r'[ \t]+',' ',content).strip()
        if not content:
            continue
        if len(content)>1000:
            raise ValueError('单句字幕超过 1000 字，请拆分 SRT 时间轴。')
        numbers = list(map(int,match.groups()))
        start = numbers[0]*3600+numbers[1]*60+numbers[2]+numbers[3]/1000
        finish = numbers[4]*3600+numbers[5]*60+numbers[6]+numbers[7]/1000
        if finish<=start:
            raise ValueError('字幕结束时间须晚于开始时间。')
        cues.append({'index':len(cues),'start':start,'end':finish,'text':content})
    if not cues:
        raise ValueError('字幕中没有可用文字。')
    if len(cues)>5000:
        raise ValueError('字幕超过 5000 句，请拆分文件。')
    return cues


def match_emoji(text):
    normalized = unicodedata.normalize('NFKC',text).casefold()
    for item in CATALOG.values():
        if item['emoji'].replace('\ufe0f','') in normalized.replace('\ufe0f',''):
            return item['id'],item['emoji']
    # Concrete subject beats a generic modifier: "perfect gift" is a gift, not a checkmark.
    weights = {'gift':100,'money':90,'shop':80,'coffee':80,'home':80,'food':80,'strong':80,
               'music':80,'phone':80,'beauty':80,'fashion':80,'travel':80,'dog':80,'cat':80,
               'book':80,'nature':80,'love':60,'check':10,'no':10,'time':20,'fast':20,'sparkles':25}
    hits = []
    for order,item in enumerate(CATALOG.values()):
        for word in item['keywords']:
            if re.search('[\u3400-\u9fff]',word):
                found = word in normalized
            else:
                found = re.search(r'(?<![a-z0-9])'+re.escape(word)+r'(?![a-z0-9])',normalized) is not None
            if found:
                hits.append((weights.get(item['id'],50),len(word),-order,item['id'],word))
    if hits:
        _,_,_,identity,word = max(hits)
        return identity,word
    return None,''


def inspect_cues(text,config):
    settings = validate_caption_config(config)
    result = []
    for cue in parse_srt(text):
        suggested,keyword = match_emoji(cue['text'])
        override = settings['emoji_overrides'].get(str(cue['index']))
        if settings['emoji_mode']=='off':
            selected = None
        elif override is not None:
            selected = None if override=='none' else override
        elif settings['emoji_mode']=='fixed':
            selected = settings['emoji_fixed']
        else:
            selected = suggested
        result.append({**cue,'suggested':suggested,'keyword':keyword,'emoji_id':selected,
                       'emoji':CATALOG[selected]['emoji'] if selected else '',
                       'emoji_url':CATALOG[selected]['url'] if selected else None,
                       'override':override})
    return result


def _ass_time(value):
    total = round(value*100)
    hours,total = divmod(total,360000)
    minutes,total = divmod(total,6000)
    seconds,centiseconds = divmod(total,100)
    return f'{hours}:{minutes:02d}:{seconds:02d}.{centiseconds:02d}'


def _safe_text(value):
    return value.replace('\\','＼').replace('{','｛').replace('}','｝').replace('\n',r'\N')


def _units(text):
    return sum(1 if unicodedata.east_asian_width(char) in ('W','F') else .56 for char in text)


def _wrap(text,capacity):
    lines=[]
    for paragraph in text.splitlines():
        current=''
        tokens=re.findall(r'[\u3400-\u9fff]|[^\s\u3400-\u9fff]+|[ \t]+',paragraph)
        for token in tokens:
            if current and _units(current+token)>capacity:
                lines.append(current.strip());current=''
            while _units(token)>capacity and len(token)>1:
                cut=max(1,int(capacity/.56))
                lines.append(token[:cut]);token=token[cut:]
            current+=token
        if current.strip():lines.append(current.strip())
    return lines or ['']


def _styled_text(text,keyword,accent,highlight,primary='&H00FFFFFF'):
    safe = _safe_text(text)
    if highlight and keyword and keyword not in [v['emoji'] for v in CATALOG.values()]:
        pattern = re.compile(re.escape(_safe_text(keyword)),re.I)
        safe = pattern.sub(lambda m:r'{\c'+accent+r'}'+m[0]+r'{\c'+primary+r'&}',safe)
    return safe


def _measure_white_boxes(directory, header, events, width, height, run_ffmpeg):
    # Use the same libass layout as the final render, one cue per synthetic frame.
    layout=directory/'whitebox-layout.ass'
    bounds=directory/'whitebox-bounds.txt'
    frames=[]
    for index,event in enumerate(events):
        parts=event.split(',',3)
        frames.append(','.join([parts[0],_ass_time(index/25),_ass_time((index+1)/25),parts[3]]))
    layout.write_text(header+'\n'.join(frames)+'\n',encoding='utf-8-sig')
    args=['-f','lavfi','-i',f'color=black:s={width}x{height}:r=25',
          '-vf',"ass=filename='whitebox-layout.ass',bbox=min_val=32,metadata=mode=print:file=whitebox-bounds.txt",
          '-frames:v',str(len(events)),'-an','-f','null','-']
    try:
        if run_ffmpeg is None:
            import subprocess
            from engine import binary, CREATE_FLAGS
            subprocess.run([binary('ffmpeg'),'-v','error','-nostdin',*args],cwd=directory,
                           check=True,capture_output=True,timeout=180,creationflags=CREATE_FLAGS)
        else:
            run_ffmpeg(args,directory,len(events)/25,lambda _:None)
        values=bounds.read_text(encoding='utf-8')
        boxes=[]
        for frame in re.split(r'(?m)^frame:',values)[1:]:
            index=int(frame.split()[0])
            box=dict(re.findall(r'(?m)^lavfi\.bbox\.(x1|y1|w|h)=(\d+)',frame))
            if index!=len(boxes) or len(box)!=4:
                raise ValueError('无法测量白底字幕圆角，请检查字幕文字或字体。')
            boxes.append(tuple(int(box[k]) for k in ('x1','y1','w','h')))
        if len(boxes)!=len(events):
            raise ValueError('无法测量白底字幕圆角，请检查字幕文字或字体。')
        return boxes
    finally:
        layout.unlink(missing_ok=True)
        bounds.unlink(missing_ok=True)


def _rounded_backplate(x,y,w,h,r):
    k=round(r*.5523)
    path=(f'm {r} 0 l {w-r} 0 b {w-r+k} 0 {w} {r-k} {w} {r} '
          f'l {w} {h-r} b {w} {h-r+k} {w-r+k} {h} {w-r} {h} '
          f'l {r} {h} b {r-k} {h} 0 {h-r+k} 0 {h-r} '
          f'l 0 {r} b 0 {r-k} {r-k} 0 {r} 0')
    return rf'{{\an7\pos({x},{y})\p1\bord0\shad0\1c&HFFFFFF&\1a&H00&}}'+path


def create_track(text,config,directory,width,height,duration,word_timings=None,
                 timing_method='estimated-word-duration',run_ffmpeg=None):
    directory=Path(directory)
    settings=validate_caption_config(config)
    cues=inspect_cues(text,settings)
    style=settings['subtitle_style']
    short=min(width,height)
    size=round(config.get('subtitle_size',20)*short/360)
    margin=round(width*.09)
    anchor=round(height*(.84 if settings['subtitle_position']=='bottom' else .69))
    profiles={
      'classic':('Microsoft YaHei','&H00FFFFFF','&H00000000',2.0,0,1),
      'pop':('Microsoft YaHei','&H0087F9FF','&H00171725',3.0,2,1),
      'neon':('Microsoft YaHei','&H00FFFFFF','&H00D969AB',1.2,0,1),
      'comic':('Arial Black','&H0097F5FF','&H00121122',3.6,3,1),
      'gold':('Microsoft YaHei','&H0085D6FF','&H99000000',8.0,0,3),
      'mint':('Microsoft YaHei','&H00B2FFD4','&H0014201B',2.2,0,1),
      'progressive':('Arial Black','&H0055EFFF','&H00131313',3.0,1,1),
      'whitebox':('Microsoft YaHei','&H00000000','&H00000000',0,14,4),
      'yellowbox':('Microsoft YaHei','&H00000000','&H00000000',0,14,4),
    }
    font,primary,outline,border,shadow,borderstyle=profiles[style]
    back={'whitebox':'&H00FFFFFF','yellowbox':'&H004DDBFF'}.get(style,'&H99000000')
    scale=short/720
    header=(f'[Script Info]\nScriptType: v4.00+\nPlayResX: {width}\nPlayResY: {height}\n'
            'WrapStyle: 2\nScaledBorderAndShadow: yes\n\n[V4+ Styles]\n'
            'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n'
            f'Style: Main,{font},{size},{primary},&H00E8E8E8,{outline},{back},-1,0,0,0,100,100,0,0,{borderstyle},{border*scale:.2f},{shadow*scale:.2f},2,{margin},{margin},0,1\n'
            f'Style: Glow,{font},{size},&H99FFFFFF,&H99FFFFFF,&H00D969AB,&H00000000,-1,0,0,0,100,100,0,0,1,{6*scale:.2f},0,2,{margin},{margin},0,1\n'
            '\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')
    events=[]
    groups=defaultdict(list)
    metadata=[]
    for cue in cues:
        if cue['start']>=duration:continue
        start,finish=cue['start'],min(duration,cue['end'])
        if finish-start<.01:continue
        content=cue['text']
        if style=='comic':
            content=content.upper()
        if cue['emoji_id']:
            symbol=CATALOG[cue['emoji_id']]['emoji']
            content=content.replace(symbol,'').replace(symbol.replace('\ufe0f',''),'').strip() or cue['text']
        lines=_wrap(content,(width-2*margin)/size)
        font_size=size
        while len(lines)>3 and font_size>max(12,round(short/40)):
            font_size-=1
            lines=_wrap(content,(width-2*margin)/font_size)
        if len(lines)>6:
            raise ValueError('单句字幕太长，无法清晰排版；请把该句拆成更短的 SRT 时间段。')
        display='\n'.join(lines)
        position=rf'\an2\pos({width//2},{anchor})\fs{font_size}'
        accent='&H0044D1FF&' if style=='comic' else '&H00E2A2FF&'
        styled=_styled_text(display,cue['keyword'],accent,style in ('pop','comic'),primary)
        if style=='pop':animation=r'\fad(70,100)\fscx88\fscy88\t(0,150,\fscx106\fscy106)\t(150,230,\fscx100\fscy100)'
        elif style=='comic':animation=rf'\frz{(-1 if cue["index"]%2 else 1)*1.4}\fad(50,90)'
        elif style=='neon':animation=r'\fad(160,140)'
        elif style=='gold':animation=r'\fad(120,120)'
        else:animation=''
        if style=='progressive':
            actual=[w for w in (word_timings or []) if start-.002<=w['start']<finish-.001]
            tokens=re.findall(r'[\u3400-\u9fff]|[^\s\u3400-\u9fff]+|\s+',display)
            spoken_tokens=[t for t in tokens if not t.isspace()]
            if len(actual)!=len(spoken_tokens):
                actual=estimated_words(display,start,finish)
                method='estimated-word-duration'
            else:method=timing_method
            budget=round((finish-start)*100);cursor=0;parts=[]
            first=max(0,round((actual[0]['start']-start)*100)) if actual else 0
            if first:parts.append(rf'{{\k{first}}}')
            for token in tokens:
                if token.isspace():parts.append(_safe_text(token));continue
                next_start=actual[cursor+1]['start'] if cursor+1<len(actual) else finish
                begin=actual[cursor]['start'] if cursor<len(actual) else start
                step=max(0,round((next_start-start)*100)-round((begin-start)*100))
                parts.append(rf'{{\k{step}}}'+_safe_text(token));cursor+=1
            styled=''.join(parts)
        elif style=='mint':
            # Duration-proportional fill; not forced alignment to speech words.
            chars=[char for char in display if char!='\n']
            budget=round((finish-start)*100)
            tokens=[]
            cursor=0
            for char in display:
                if char=='\n':tokens.append(r'\N');continue
                step=(cursor+1)*budget//max(1,len(chars))-cursor*budget//max(1,len(chars))
                tokens.append(rf'{{\kf{step}}}'+_safe_text(char));cursor+=1
            styled=''.join(tokens)
        tag='{'+position+animation+'}'
        if style=='neon':
            glow_tag='{'+position+rf'\blur{3*scale:.1f}\fad(160,140)'+'}'
            events.append(f'Dialogue: 0,{_ass_time(start)},{_ass_time(finish)},Glow,,0,0,0,,{glow_tag}{_safe_text(display)}')
        events.append(f'Dialogue: 1,{_ass_time(start)},{_ass_time(finish)},Main,,0,0,0,,{tag}{styled}')
        item={**cue,'end':finish,'style':style,'font_size':font_size,'lines':len(lines)}
        if style=='progressive':item.update(words=actual,timing_method=method)
        if cue['emoji_id']:
            emoji_size=round(settings['emoji_size']*short/720)
            if settings['emoji_position']=='above':
                x=(width-emoji_size)//2
                y=max(6,round(anchor-len(lines)*font_size*1.24-emoji_size-short*.025))
            else:
                x=width-emoji_size-round(width*.075)
                y=round(height*.20)
            next_start=cues[cue['index']+1]['start'] if cue['index']+1<len(cues) else finish
            emoji_end=min(finish,next_start)
            if emoji_end>start:
                groups[cue['emoji_id']].append({'start':start,'end':emoji_end,'x':x,'y':y})
            item.update(emoji_x=x,emoji_y=y,emoji_size=emoji_size,emoji_end=emoji_end)
        metadata.append(item)
    if style=='whitebox' and events:
        boxes=_measure_white_boxes(directory,header,events,width,height,run_ffmpeg)
        layers=[]
        for event,(x,y,w,h) in zip(events,boxes):
            _,begin,end,_=event.split(',',3)
            radius=max(1,min(w//3,h//3,round(short*.024)))
            layers.append(f'Dialogue: 0,{begin},{end},Main,,0,0,0,,{_rounded_backplate(x,y,w,h,radius)}')
        # The measured square background is only used in the prepass.
        header=header.replace(f',4,{border*scale:.2f},{shadow*scale:.2f},2,',',1,0,0,2,',1)
        events=layers+events
    (directory/'captions.ass').write_text(header+'\n'.join(events)+'\n',encoding='utf-8-sig')
    (directory/'captions-meta.json').write_text(json.dumps(metadata,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'groups':dict(groups),'emoji_size':round(settings['emoji_size']*short/720),
            'metadata':metadata,'filter':"ass=filename='captions.ass'"}


def emoji_filters(track,first_input,base_label='captionbase'):
    inputs=[]
    filters=[]
    previous=base_label
    for offset,(identity,items) in enumerate(track['groups'].items()):
        image=ROOT/'static'/'emoji'/(identity+'.png')
        if not image.is_file():raise ValueError('Emoji 素材缺失：'+identity)
        inputs.append(str(image))
        input_index=first_input+offset
        asset_label=f'emojiasset{offset}'
        output_label=f'captionmix{offset}'
        size=track['emoji_size']
        filters.append(f'[{input_index}:v]scale={size}:{size},format=rgba[{asset_label}]')
        enable='+'.join(f'gte(t,{item["start"]:.3f})*lt(t,{item["end"]:.3f})' for item in items)
        # Sum disjoint intervals rather than a deeply nested expression for long caption files.
        xs='+'.join(f'gte(t,{item["start"]:.3f})*lt(t,{item["end"]:.3f})*{item["x"]}' for item in items)
        ys='+'.join(f'gte(t,{item["start"]:.3f})*lt(t,{item["end"]:.3f})*({item["y"]}+8*exp(-18*max(0,t-{item["start"]:.3f})))' for item in items)
        filters.append(f'[{previous}][{asset_label}]overlay=x=\'{xs}\':y=\'{ys}\':enable=\'{enable}\':eof_action=repeat:shortest=1[{output_label}]')
        previous=output_label
    filters.append(f'[{previous}]format=yuv420p[video]')
    return inputs,filters
