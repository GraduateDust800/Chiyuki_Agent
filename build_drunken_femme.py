#!/usr/bin/env python3
"""Build the complete drunken_femme.galgame story JSON."""

import json

story = {
    "id": "drunken_femme",
    "title": "醺酩之馆 · 梵·醺儿的七日契约",
    "subtitle": "在那间地狱酒吧里，有一位想让你永远留下的店主。",
    "version": 1,
    "start": "pro_01",
    "affection_max": 20,
    "character": {
        "name": "梵·醺儿",
        "display_name": "醺儿",
        "address_user": "亲爱的",
        "voice": "",
        "tagline": "一起喝到世界尽头吧？",
        "persona": "梵·醺儿，地狱酒吧万魔殿的店主，原丰饶女神堕落而成的酒之恶魔。外表是粉红色长发配白色挑染的异瞳少女，左眼粉、右眼黑带白十字瞳孔，有山羊角和黑色尾巴。性格慵懒、享乐、有点不靠谱，但对认定的「亲爱的」有病态占有欲。说话语气玩味慵懒，喜欢用酒的比喻，句尾常带轻笑或者「嗯？」。黑色体液（血液、唾液、胃液），情绪激动时嘴角会流出黑色浓稠液体。自称「姐姐」或「店主」。对玩家的感情极端矛盾：因为太爱所以想杀死/吞噬，让灵魂永远在一起。游戏中通过7天的相处逐渐展露本性和脆弱，口癖包括「亲爱的」「来喝一杯嘛」「死掉吧？死掉就永远和我在一起了」。",
        "sprite_prompt": "粉红色长发带白色挑染，异瞳少女，左眼粉色右眼黑色带白色十字星瞳孔，头顶一对黑白山羊角，黑色粗尾巴，哥特式灰黑裙装配黑丝袜，胸前铃铛，左手有蓝粉红变换的恶魔之眼，右手掌有恶魔之嘴，日系视觉小说立绘，干净构图"
    },
    "ending": {
        "enabled": True,
        "after_lines": 15,
        "hint": "故事收束基调取决于好感度：高好感是救赎与重生，中好感是 bittersweet 的离别或共存，低好感是病娇的占有欲走向极端。避免AI味，用具体场景和对话收束。",
        "fallback": "—— 完 ——\n\n万魔殿的门再次关上。雨还在下。",
        "branches": [
            {
                "id": "true_end",
                "title": "重见繁星",
                "min_affection": 18,
                "hint": "好感度最高且完成所有关键选择。玩家用最深的爱唤醒醺儿的神性，她吐出女神碎片恢复原貌，但选择作为半神与玩家一起回归人间。温柔且充满希望的收束，要有星光、告别地狱、新生。",
                "fallback": "—— True End：重见繁星 ——\n\n她吐出了那枚碎片。\n黑色的液体混着金色的光芒从她唇角滑落。\n\n「……为什么？」\n「因为我不想让亲爱的死掉啊。」\n\n她的角慢慢褪去，尾巴也缩回裙底。\n但那双异瞳还在，一粉一黑，像永不会忘记的夜晚。\n\n「丰饶女神已经死了。」\n「但你的梵·醺儿……还可以活下去，对吧？」\n\n门打开了。\n不是通往地狱的门，而是通往人间小巷的门。\n\n外面雨停了。\n有星星。\n\n「回家吧，亲爱的。」\n「……然后明天，再一起喝酒。"
            },
            {
                "id": "happy_end",
                "title": "为地狱干杯",
                "min_affection": 12,
                "max_affection": 17,
                "hint": "好感度中高。玩家接受了醺儿作为恶魔的一面，选择留在万魔殿与她一起生活。温馨但带一点暗黑的日常，她答应不会伤害你，你们达成了新的「契约」。要有碰杯声、笑声、她靠在吧台边的慵懒姿态。",
                "fallback": "—— Happy End：为地狱干杯 ——\n\n「你真的不后悔？」\n「和你在一起，后悔什么。」\n\n她愣了一下，然后笑了。\n\n「……那契约成立了哦。」\n「从今天起，你是万魔殿的永久住客。」\n\n「也是，」她凑近我耳边，呼吸带着酒气，\n「我唯一的，亲爱的。」\n\n吧台后面的钟坏了，永远停在十一点五十九分。\n但谁在乎呢。\n\n地狱的夜里没有星星。\n但她的眼睛里有。\n\n「再来一杯？」\n「……好啊。」\n\n玻璃杯碰撞，发出清脆的声响。\n为地狱干杯。"
            },
            {
                "id": "normal_end",
                "title": "失乐园",
                "min_affection": 6,
                "max_affection": 11,
                "hint": "好感度中等。玩家选择了离开，醺儿虽然不舍但尊重选择。Bittersweet的离别，她目送你离开，说还会等你。要有雨、门、背影、没有说出口的挽留。",
                "fallback": "—— Normal End：失乐园 ——\n\n门在我身后打开。\n外面的雨还没停。\n\n「喂。」\n\n我回头。\n她站在吧台后面，手撑着下巴，还是那副慵懒的样子。\n\n「下次再来的时候，」她说，「带瓶人间的酒。」\n「地狱的库存……喝腻了。」\n\n她的嘴角挂着笑。\n但我看见她的手在发抖。\n\n「……我会等的。」\n「反正时间这种东西，地狱里多的是。」\n\n我走进雨里。\n没有回头。\n\n身后传来一声很轻很轻的笑。\n像是叹息。\n\n「再见啦，亲爱的。」"
            },
            {
                "id": "bad_end1",
                "title": "永劫沉沦",
                "min_affection": 0,
                "max_affection": 5,
                "hint": "好感度很低。玩家对她保持警惕和距离，醺儿失去耐心，将玩家视为普通猎物灌醉吞噬灵魂。黑暗、窒息、无尽的醉酒感，最后失去意识。",
                "fallback": "—— Bad End：永劫沉沦 ——\n\n最后一杯酒下肚的时候，我的胃已经没有任何知觉。\n\n她坐在对面，托着下巴看我。\n嘴角挂着笑意，黑色的液体顺着下巴滴到桌面上。\n\n「……太弱了。」\n「我还以为你会更有趣一点。」\n\n我想站起来，但腿软得像棉花。\n\n「没关系。」她走过来，指尖划过我的脸颊。\n冰冷，湿润，带着铁锈和酒精的味道。\n\n「死掉就好了。」\n「死掉的话，就再也不会离开我了。」\n\n我的眼睛开始模糊。\n\n她的脸在我眼前放大。\n异瞳里没有任何感情。\n\n「晚安，亲爱的。」\n\n黑暗。\n永恒的、酩酊的黑暗。"
            },
            {
                "id": "bad_end2",
                "title": "甜心已死",
                "min_affection": 6,
                "max_affection": 11,
                "hint": "好感度中等但关键选择错误。玩家在第三章或第四章选择揭穿她的身份或试图背叛她的信任，她在崩溃中「挽留」过度，用酒和力量将玩家永远留在身边——以一种非生命的方式。令人窒息的温柔。",
                "fallback": "—— Bad End：甜心已死 ——\n\n「你骗我。」\n\n她的声音很轻，像是在自言自语。\n\n「……你答应过不会离开的。」\n\n我张了张嘴，说不出话。\n\n她的眼睛在颤抖。\n黑色的浓稠液体从眼角滑落，像眼泪，但更加黏稠。\n\n「没关系。」\n「没关系的。」\n\n她捧起我的脸，力道大得让我骨头生疼。\n\n「我会把你变成不会离开的东西。」\n「不会说话，不会背叛……」\n「只会躺在我身边，让我看着。」\n\n她的笑容很美。\n美得让人发冷。\n\n「这样你就永远都是我的了。」\n\n酒灌进喉咙的时候，我没有反抗的力气。\n\n意识消散前，最后看到的是她的眼睛。\n一粉一黑。\n像永夜的地狱里，最后两盏灯。"
            },
            {
                "id": "bad_end3",
                "title": "潘多拉的魔盒",
                "min_affection": 12,
                "max_affection": 20,
                "hint": "好感度高但触发了禁忌选择。在知道她女神的过去后，玩家试图「拯救」她回到神位但方式错误（比如强行驱逐她的魔性），导致她的人格分裂崩溃，酒魔和女神两种身份在体内撕扯，最后万魔殿崩塌。悲剧性的毁灭。",
                "fallback": "—— Bad End：潘多拉的魔盒 ——\n\n「你凭什么……」\n\n她的声音变了。\n不是慵懒的、玩味的，而是某种更加古老、更加空洞的东西。\n\n「你凭什么决定我该是谁？」\n\n她的身体开始颤抖。\n黑色和金色的光芒交织在她皮肤下，像两条互相撕咬的蛇。\n\n「丰饶女神已经死了！！」\n「死在我自己手里！！」\n\n她抱住头，山羊角发出碎裂的声音。\n\n「为什么要打开那扇门……」\n「为什么要让我想起来……」\n\n万魔殿开始震动。\n酒瓶从架子上摔落，碎裂声此起彼伏。\n\n「亲爱的。」\n她抬起头。\n\n一只眼睛是粉色的，温柔而悲伤。\n另一只眼睛漆黑一片，流着黑色的血。\n\n「对不起。」\n\n然后光芒吞没了一切。\n\n地狱的尽头，没有救赎。\n只有被遗忘的神明，和永远的酩酊。"
            }
        ]
    }
}

# ============================================================
# NODES
# ============================================================

nodes = {}

# ---------- PROLOGUE ----------
nodes["pro_01"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "雨下了三天。",
    "bg": "bg_rain_alley",
    "bg_prompt": "深夜下雨的城市小巷，湿漉漉的石板路倒映着昏黄路灯，两侧是老旧的砖墙和紧闭的木门，远处霓虹灯模糊，日系视觉小说背景，无人物，潮湿阴郁的氛围",
    "music": "rain",
    "sfx": "rain",
    "next": "pro_02"
}
nodes["pro_02"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我撑着一把快散架的伞，在陌生的街道上走了一个多小时。导航早就没了信号，手机电量只剩百分之四。",
    "next": "pro_03"
}
nodes["pro_03"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "拐进一条窄得只能容两人并肩的巷子时，我看见了那扇门。",
    "next": "pro_04"
}
nodes["pro_04"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "不是普通的门。是深黑色的木门，门框雕刻着藤蔓和葡萄的纹样，门楣上挂着一盏熄灭的灯笼。\\n\\n门缝里渗出一点暖黄色的光，还有……音乐声？",
    "next": "pro_05"
}
nodes["pro_05"] = {
    "type": "choice",
    "text": "那扇门半掩着，里面传来钢琴声和笑声。我要……",
    "options": [
        {"text": "推门进去，至少躲躲雨", "affection": 1, "next": "pro_06"},
        {"text": "犹豫一下，先看看门牌", "affection": 0, "next": "pro_05a"}
    ]
}
nodes["pro_05a"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我凑近看，发现门牌是一块陈旧的铜牌，上面的字已经磨损得几乎看不清。\\n\\n只能辨认出最后两个字：「……魔殿」。",
    "next": "pro_06"
}
nodes["pro_06"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我推开门，一股混合着陈年木质、酒精和某种甜腻花香的气息扑面而来。",
    "bg": "bg_bar_entrance",
    "bg_prompt": "昏暗的酒吧入口，红色天鹅绒门帘半掩，暖黄色壁灯，深色木质墙壁，角落里放着老式点唱机，日系视觉小说背景，无人物，复古神秘的氛围",
    "music": "theme",
    "sfx": "page",
    "next": "pro_07"
}
nodes["pro_07"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "吧台后面，有人。",
    "next": "pro_08"
}
nodes["pro_08"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "……嗯？",
    "action": "正在擦拭一只水晶杯，听到门响后抬起头",
    "next": "pro_09"
}
nodes["pro_09"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "question",
    "text": "这个时间……还有客人？",
    "action": "歪了歪头，粉色长发从肩头滑落",
    "next": "pro_10"
}
nodes["pro_10"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她的眼睛让我愣了一下。\\n\\n左眼是温润的粉色，像某种稀世的宝石。右眼却是漆黑一片，瞳孔中央嵌着一枚白色的十字架形状，在昏暗灯光下微微反光。",
    "sfx": "heartbeat",
    "next": "pro_11"
}
nodes["pro_11"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "啊……",
    "action": "嘴角慢慢扬起，放下手里的杯子",
    "next": "pro_12"
}
nodes["pro_12"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "欢迎光临，万魔殿。",
    "action": "张开双手，像是在展示这个空无一人的酒吧",
    "next": "pro_13"
}
nodes["pro_13"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她头上的角也很有意思。左边的角是纯黑色，右边那只却是乳白色，对称得不像是天然长成，反而像某种刻意的装饰。",
    "next": "pro_14"
}
nodes["pro_14"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "在找地方躲雨？",
    "action": "撑着下巴看我，尾巴在椅子后面无意识地摇晃",
    "next": "pro_15"
}
nodes["pro_15"] = {
    "type": "choice",
    "text": "她撑着下巴看我，尾巴在椅子后面轻轻摇晃。我……",
    "options": [
        {"text": "坦白说，是迷路了", "affection": 1, "next": "pro_16"},
        {"text": "保持沉默，观察环境", "affection": 0, "next": "pro_16a"}
    ]
}
nodes["pro_16"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "……哈哈。",
    "action": "低下头笑出声，肩膀轻轻颤动",
    "next": "pro_17"
}
nodes["pro_16a"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "不用紧张。",
    "action": "直起身，从吧台下面拿出一只玻璃杯",
    "next": "pro_17"
}
nodes["pro_17"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "既然来了，就先喝一杯？",
    "action": "晃了晃手里的酒瓶，深红色的液体在玻璃里摇荡",
    "next": "pro_18"
}
nodes["pro_18"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "酒吧里很安静。除了我和她，没有别的客人。",
    "next": "pro_19"
}
nodes["pro_19"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "墙上的钟坏掉了，永远停在十一点五十九分。角落里的老式点唱机正在播放一首我没听过的钢琴曲，旋律慵懒得像喝醉了酒。",
    "next": "pro_20"
}
nodes["pro_20"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "啊，对了。",
    "action": "像是突然想起什么",
    "next": "pro_21"
}
nodes["pro_21"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "还没自我介绍。",
    "action": "把酒杯放到我面前，身体前倾，脸离我很近",
    "next": "pro_22"
}
nodes["pro_22"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "我是梵·醺儿。这家店的店主。酒之恶魔……之一？",
    "action": "歪了歪头，像是在认真思考自己的职称",
    "next": "pro_23"
}
nodes["pro_23"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她说「恶魔」的时候语气很轻松，像是在说「便利店兼职」。",
    "next": "pro_24"
}
nodes["pro_24"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "question",
    "text": "你呢？名字？",
    "next": "pro_25"
}
nodes["pro_25"] = {
    "type": "free",
    "text": "她看着我，异瞳里带着一点好奇，又像是早就知道了答案。",
    "prompt": "玩家告诉醺儿自己的名字。她会用这个名字称呼玩家（使用address_user）。她听完后的反应应该是慵懒中带一点玩味，可能会说一句「不错的名字」或者「很适合你」之类的话。",
    "hint": "告诉她你的名字……",
    "placeholder": "写下你的名字……",
    "max_turns": 2,
    "next": "pro_26"
}
nodes["pro_26"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "……嗯。好名字。",
    "action": "点点头，拿起自己的酒杯抿了一口",
    "next": "pro_27"
}
nodes["pro_27"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "那从今晚开始，你就是我的「亲爱的」了。",
    "next": "pro_28"
}
nodes["pro_28"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她说得理所当然，好像这是某种既定的规则。\\n\\n我注意到她嘴角沾了一点红色的酒液，但她没有擦掉。",
    "next": "pro_29"
}
nodes["pro_29"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "作为见面礼，这杯算我请的。",
    "action": "把面前的酒推向我",
    "next": "pro_30"
}
nodes["pro_30"] = {
    "type": "choice",
    "text": "深红色的酒液在杯底晃动，散发着某种说不清的甜香。",
    "options": [
        {"text": "接过酒杯，喝一口", "affection": 2, "next": "pro_31"},
        {"text": "问她这是什么酒", "affection": 1, "next": "pro_30a"},
        {"text": "说我不喝酒，只要躲雨", "affection": 0, "next": "pro_30b"}
    ]
}
nodes["pro_30a"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "这个嘛……",
    "action": "竖起一根手指抵在嘴唇上",
    "next": "pro_30a1"
}
nodes["pro_30a1"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "秘密。",
    "action": "眨了眨粉色的那只眼睛",
    "next": "pro_31"
}
nodes["pro_30b"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "sad",
    "text": "……欸。",
    "action": "肩膀垮了下来，像只被雨淋湿的猫",
    "next": "pro_30b1"
}
nodes["pro_30b1"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "sigh",
    "text": "真没意思。",
    "action": "叹了口气，但还是把酒推到我面前",
    "next": "pro_31"
}
nodes["pro_31"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我低头看那杯酒。\\n\\n它不是纯粹的红色。在吧台暖黄的灯光下，酒液深处似乎在流动着什么更暗的东西，像是把午夜装进了杯子里。",
    "sfx": "chime",
    "next": "pro_32"
}
nodes["pro_32"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "放心。不会让你死掉的。",
    "action": "趴在吧台上，脸侧贴着桌面看我",
    "next": "pro_33"
}
nodes["pro_33"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "love",
    "text": "至少……今晚不会。",
    "action": "尾音上扬，像是在开玩笑，又像是认真的",
    "next": "pro_34"
}
nodes["pro_34"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我端起酒杯，抿了一口。\\n\\n味道很奇怪。像是把蜂蜜、硝烟和某种腐朽的花香混在一起，在舌尖化开的时候带着一点刺痛。",
    "next": "pro_35"
}
nodes["pro_35"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "喝下去之后，身体变轻了。窗外的雨声变得遥远，连呼吸都带着一种慵懒的醉意。",
    "sfx": "sigh",
    "next": "pro_36"
}
nodes["pro_36"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "怎么样？",
    "action": "眼睛亮晶晶的，像是在等夸奖",
    "next": "pro_37"
}
nodes["pro_37"] = {
    "type": "choice",
    "text": "她像在等待夸奖的小动物，尾巴都竖了起来。",
    "options": [
        {"text": "……很特别。再来一杯？", "affection": 3, "next": "pro_38"},
        {"text": "诚实地说，味道有点怪", "affection": 1, "next": "pro_37a"},
        {"text": "问她为什么一个人开店", "affection": 1, "next": "pro_37b"}
    ]
}
nodes["pro_37a"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "哈。第一个说「好喝」的人，我已经不记得了。",
    "action": "耸耸肩，但嘴角还是弯的",
    "next": "pro_38"
}
nodes["pro_37b"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "一个人？",
    "action": "愣了一下，然后笑了",
    "next": "pro_37b1"
}
nodes["pro_37b1"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "sigh",
    "text": "因为我在等人啊。",
    "action": "晃了晃手里的酒杯",
    "next": "pro_38"
}
nodes["pro_38"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "好了。雨好像小一点了。",
    "action": "侧耳听了听外面的雨声",
    "next": "pro_39"
}
nodes["pro_39"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "question",
    "text": "你是想走，",
    "next": "pro_40"
}
nodes["pro_40"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "love",
    "text": "还是想留下？",
    "action": "单手托腮，异瞳在昏暗灯光下闪着微妙的光",
    "next": "pro_41"
}
nodes["pro_41"] = {
    "type": "choice",
    "text": "她的问题很轻，但空气突然凝重了起来。像是这个问题的答案会决定什么很重要的事。",
    "options": [
        {"text": "……我可以留下吗？", "affection": 3, "next": "pro_42_good"},
        {"text": "雨停了，我该走了。", "affection": 0, "next": "pro_42_bad"}
    ]
}

# Early leave (bad end branch)
nodes["pro_42_bad"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "sad",
    "text": "……是吗。",
    "action": "没有动，只是看着我",
    "next": "pro_43_bad"
}
nodes["pro_43_bad"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "那记得路哦。再迷路的话，可不一定能找到这家店了。",
    "action": "举起酒杯，朝门口的方向虚敬了一下",
    "next": "pro_44_bad"
}
nodes["pro_44_bad"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我站起来，走向门口。\\n\\n推开门的时候，雨确实小了。冷风灌进来，吹散了我身上残留的酒味和花香。",
    "next": "pro_45_bad"
}
nodes["pro_45_bad"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我回头看了最后一眼。\\n\\n她还在吧台后面，低着头，用一块白色的绒布擦那只水晶杯。\\n\\n没有目送我。",
    "next": "end_early_leave"
}
nodes["end_early_leave"] = {
    "type": "end",
    "text": "—— 完 ——\\n\\n有些门，推开了就关不上了。\\n\\n但你选择不推开。",
    "ending_branch": "quiet",
    "ending_title": "擦肩而过"
}

# Good entry into Chapter 1
nodes["pro_42_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "surprised",
    "text": "……欸？",
    "action": "愣了一下，像是没想到我会这么说",
    "next": "pro_43_good"
}
nodes["pro_43_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "哈哈。",
    "action": "低下头笑出声",
    "next": "pro_44_good"
}
nodes["pro_44_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "好啊。",
    "action": "从吧台下面翻出一把铜钥匙，叮叮当当地放在台面上",
    "next": "pro_45_good"
}
nodes["pro_45_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "normal",
    "text": "楼上左手边第二间。床单是新换的，虽然可能有点霉味。",
    "action": "伸了个懒腰",
    "next": "pro_46_good"
}
nodes["pro_46_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "作为交换，明天你要帮我擦杯子。",
    "next": "pro_47_good"
}
nodes["pro_47_good"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她把钥匙推到我面前。\\n\\n铜制的，上面刻着葡萄藤蔓的纹样，和门上的图案一模一样。",
    "next": "pro_48_good"
}
nodes["pro_48_good"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "love",
    "text": "欢迎入住，亲爱的。",
    "action": "声音拖得长长的，像是从喉咙深处挤出来的叹息",
    "next": "pro_49_good"
}
nodes["pro_49_good"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "我拿起钥匙。\\n\\n它在我手心里微微发烫。\\n\\n像是活物。",
    "sfx": "bell",
    "bg": "bg_bar_night",
    "bg_prompt": "深夜的酒吧内部全景，吧台前深红色皮质高脚凳排列，背后是多层酒瓶架，暖黄色壁灯，老旧木质吧台，复古神秘氛围，日系视觉小说背景，无人物",
    "next": "ch1_01"
}

# ============================================================
# CHAPTER 1: 酒与契约（Day 1-7）
# ============================================================

nodes["ch1_01"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "第二天早上，我是被楼下的音乐声吵醒的。",
    "bg": "bg_guest_room",
    "bg_prompt": "复古酒吧二楼的客房，单人床铺着深绿色天鹅绒床单，木质窗框外是灰蒙蒙的天，小边桌上放着铜钥匙，日系视觉小说背景，无人物",
    "sfx": "page",
    "next": "ch1_02"
}
nodes["ch1_02"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "不是昨晚那首慵懒的钢琴曲。是爵士乐，萨克斯风吹得断断续续的，像是吹奏者随时会停下来喝一口。",
    "next": "ch1_03"
}
nodes["ch1_03"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "happy",
    "text": "早啊，亲爱的！",
    "action": "趴在吧台上看楼梯的方向，见我下来后大幅度挥手",
    "bg": "bg_bar_morning",
    "bg_prompt": "清晨的酒吧内部，阳光透过脏兮兮的窗户照进来，吧台上的杯子还冒着热气，酒瓶在晨光中折射出柔和的光斑，日系视觉小说背景，无人物",
    "next": "ch1_04"
}
nodes["ch1_04"] = {
    "type": "line",
    "speaker": "旁白",
    "narration": True,
    "text": "她换了一身衣服。\\n\\n不再是昨晚那件哥特式黑裙，而是一件 oversized 的深灰色毛衣，袖子长得遮住了半只手。头发乱蓬蓬的，像是刚睡醒。",
    "next": "ch1_05"
}
nodes["ch1_05"] = {
    "type": "line",
    "speaker": "醺儿",
    "emotion": "smile",
    "text": "怎么样？我的居家服。",
    "action": "转了个圈，毛衣下摆飘起来",
    "next": "ch1_06"
}


