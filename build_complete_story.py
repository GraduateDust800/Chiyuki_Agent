#!/usr/bin/env python3
"""Build the complete drunken_femme galgame story."""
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
        "enabled": False,
        "after_lines": 15,
        "hint": "故事收束基调取决于好感度：高好感是救赎与重生，中好感是 bittersweet 的离别或共存，低好感是病娇的占有欲走向极端。避免AI味，用具体场景和对话收束。",
        "fallback": "—— 完 ——\n\n万魔殿的门再次关上。雨还在下。",
        "branches": [
            {
                "id": "true_end",
                "title": "重见繁星",
                "min_affection": 18,
                "hint": "好感度最高且完成所有关键选择。玩家用最深的爱唤醒醺儿的神性，她吐出女神碎片恢复原貌，但选择作为半神与玩家一起回归人间。温柔且充满希望的收束，要有星光、告别地狱、新生。",
                "fallback": "—— True End：重见繁星 ——\n\n她吐出了那枚碎片。\n黑色的液体混着金色的光芒从她唇角滑落。\n\n「……为什么？」\n「因为我不想让亲爱的死掉啊。」\n\n她的角慢慢褪去，尾巴也缩回裙底。\n但那双异瞳还在，一粉一黑，像永不会忘记的夜晚。\n\n「丰饶女神已经死了。」\n「但你的梵·醺儿……还可以活下去，对吧？」\n\n门打开了。\n不是通往地狱的门，而是通往人间小巷的门。\n\n外面雨停了。\n有星星。\n\n「回家吧，亲爱的。」\n「……然后明天，再一起喝酒。」"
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

nodes = {}

# ============================================================
# PROLOGUE (49 nodes up to ch1_01)
# ============================================================

nodes["pro_01"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "雨下了三天。",
    "bg": "bg_rain_alley",
    "bg_prompt": "深夜下雨的城市小巷，湿漉漉的石板路倒映着昏黄路灯，两侧是老旧的砖墙和紧闭的木门，远处霓虹灯模糊，日系视觉小说背景，无人物，潮湿阴郁的氛围",
    "music": "rain", "sfx": "rain", "next": "pro_02"
}
nodes["pro_02"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我撑着一把快散架的伞，在陌生的街道上走了一个多小时。导航早就没了信号，手机电量只剩百分之四。",
    "next": "pro_03"
}
nodes["pro_03"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "拐进一条窄得只能容两人并肩的巷子时，我看见了那扇门。",
    "next": "pro_04"
}
nodes["pro_04"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "不是普通的门。是深黑色的木门，门框雕刻着藤蔓和葡萄的纹样，门楣上挂着一盏熄灭的灯笼。\n\n门缝里渗出一点暖黄色的光，还有……音乐声？",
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
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我凑近看，发现门牌是一块陈旧的铜牌，上面的字已经磨损得几乎看不清。\n\n只能辨认出最后两个字：「……魔殿」。",
    "next": "pro_06"
}
nodes["pro_06"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我推开门，一股混合着陈年木质、酒精和某种甜腻花香的气息扑面而来。",
    "bg": "bg_bar_entrance",
    "bg_prompt": "昏暗的酒吧入口，红色天鹅绒门帘半掩，暖黄色壁灯，深色木质墙壁，角落里放着老式点唱机，日系视觉小说背景，无人物，复古神秘的氛围",
    "music": "theme", "sfx": "page", "next": "pro_07"
}
nodes["pro_07"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "吧台后面，有人。", "next": "pro_08"
}
nodes["pro_08"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "……嗯？",
    "action": "正在擦拭一只水晶杯，听到门响后抬起头", "next": "pro_09"
}
nodes["pro_09"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "这个时间……还有客人？",
    "action": "歪了歪头，粉色长发从肩头滑落", "next": "pro_10"
}
nodes["pro_10"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的眼睛让我愣了一下。\n\n左眼是温润的粉色，像某种稀世的宝石。右眼却是漆黑一片，瞳孔中央嵌着一枚白色的十字架形状，在昏暗灯光下微微反光。",
    "sfx": "heartbeat", "next": "pro_11"
}
nodes["pro_11"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "啊……",
    "action": "嘴角慢慢扬起，放下手里的杯子", "next": "pro_12"
}
nodes["pro_12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "欢迎光临，万魔殿。",
    "action": "张开双手，像是在展示这个空无一人的酒吧", "next": "pro_13"
}
nodes["pro_13"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她头上的角也很有意思。左边的角是纯黑色，右边那只却是乳白色，对称得不像是天然长成，反而像某种刻意的装饰。",
    "next": "pro_14"
}
nodes["pro_14"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "在找地方躲雨？",
    "action": "撑着下巴看我，尾巴在椅子后面无意识地摇晃", "next": "pro_15"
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
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "……哈哈。",
    "action": "低下头笑出声，肩膀轻轻颤动", "next": "pro_17"
}
nodes["pro_16a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "不用紧张。",
    "action": "直起身，从吧台下面拿出一只玻璃杯", "next": "pro_17"
}
nodes["pro_17"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "既然来了，就先喝一杯？",
    "action": "晃了晃手里的酒瓶，深红色的液体在玻璃里摇荡", "next": "pro_18"
}
nodes["pro_18"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "酒吧里很安静。除了我和她，没有别的客人。", "next": "pro_19"
}
nodes["pro_19"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "墙上的钟坏掉了，永远停在十一点五十九分。角落里的老式点唱机正在播放一首我没听过的钢琴曲，旋律慵懒得像喝醉了酒。", "next": "pro_20"
}
nodes["pro_20"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "啊，对了。",
    "action": "像是突然想起什么", "next": "pro_21"
}
nodes["pro_21"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "还没自我介绍。",
    "action": "把酒杯放到我面前，身体前倾，脸离我很近", "next": "pro_22"
}
nodes["pro_22"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "我是梵·醺儿。这家店的店主。酒之恶魔……之一？",
    "action": "歪了歪头，像是在认真思考自己的职称", "next": "pro_23"
}
nodes["pro_23"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她说「恶魔」的时候语气很轻松，像是在说「便利店兼职」。", "next": "pro_24"
}
nodes["pro_24"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你呢？名字？", "next": "pro_25"
}
nodes["pro_25"] = {
    "type": "free",
    "text": "她看着我，异瞳里带着一点好奇，又像是早就知道了答案。",
    "prompt": "玩家告诉醺儿自己的名字。她会用这个名字称呼玩家（使用address_user）。她听完后的反应应该是慵懒中带一点玩味，可能会说一句「不错的名字」或者「很适合你」之类的话。",
    "hint": "告诉她你的名字……",
    "placeholder": "写下你的名字……",
    "max_turns": 2, "next": "pro_26"
}
nodes["pro_26"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "……嗯。好名字。",
    "action": "点点头，拿起自己的酒杯抿了一口", "next": "pro_27"
}
nodes["pro_27"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "那从今晚开始，你就是我的「亲爱的」了。", "next": "pro_28"
}
nodes["pro_28"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她说得理所当然，好像这是某种既定的规则。\n\n我注意到她嘴角沾了一点红色的酒液，但她没有擦掉。", "next": "pro_29"
}
nodes["pro_29"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "作为见面礼，这杯算我请的。",
    "action": "把面前的酒推向我", "next": "pro_30"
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
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "这个嘛……",
    "action": "竖起一根手指抵在嘴唇上", "next": "pro_30a1"
}
nodes["pro_30a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "秘密。",
    "action": "眨了眨粉色的那只眼睛", "next": "pro_31"
}
nodes["pro_30b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……欸。",
    "action": "肩膀垮了下来，像只被雨淋湿的猫", "next": "pro_30b1"
}
nodes["pro_30b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "真没意思。",
    "action": "叹了口气，但还是把酒推到我面前", "next": "pro_31"
}
nodes["pro_31"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我低头看那杯酒。\n\n它不是纯粹的红色。在吧台暖黄的灯光下，酒液深处似乎在流动着什么更暗的东西，像是把午夜装进了杯子里。",
    "sfx": "chime", "next": "pro_32"
}
nodes["pro_32"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "放心。不会让你死掉的。",
    "action": "趴在吧台上，脸侧贴着桌面看我", "next": "pro_33"
}
nodes["pro_33"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "至少……今晚不会。",
    "action": "尾音上扬，像是在开玩笑，又像是认真的", "next": "pro_34"
}
nodes["pro_34"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我端起酒杯，抿了一口。\n\n味道很奇怪。像是把蜂蜜、硝烟和某种腐朽的花香混在一起，在舌尖化开的时候带着一点刺痛。", "next": "pro_35"
}
nodes["pro_35"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "喝下去之后，身体变轻了。窗外的雨声变得遥远，连呼吸都带着一种慵懒的醉意。",
    "sfx": "sigh", "next": "pro_36"
}
nodes["pro_36"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "怎么样？",
    "action": "眼睛亮晶晶的，像是在等夸奖", "next": "pro_37"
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
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "哈。第一个说「好喝」的人，我已经不记得了。",
    "action": "耸耸肩，但嘴角还是弯的", "next": "pro_38"
}
nodes["pro_37b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "一个人？",
    "action": "愣了一下，然后笑了", "next": "pro_37b1"
}
nodes["pro_37b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "因为我在等人啊。",
    "action": "晃了晃手里的酒杯", "next": "pro_38"
}
nodes["pro_38"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "好了。雨好像小一点了。",
    "action": "侧耳听了听外面的雨声", "next": "pro_39"
}
nodes["pro_39"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你是想走，", "next": "pro_40"
}
nodes["pro_40"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "还是想留下？",
    "action": "单手托腮，异瞳在昏暗灯光下闪着微妙的光", "next": "pro_41"
}
nodes["pro_41"] = {
    "type": "choice",
    "text": "她的问题很轻，但空气突然凝重了起来。像是这个问题的答案会决定什么很重要的事。",
    "options": [
        {"text": "……我可以留下吗？", "affection": 3, "next": "pro_42_good"},
        {"text": "雨停了，我该走了。", "affection": 0, "next": "pro_42_bad"}
    ]
}

# Early leave
nodes["pro_42_bad"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……是吗。",
    "action": "没有动，只是看着我", "next": "pro_43_bad"
}
nodes["pro_43_bad"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "那记得路哦。再迷路的话，可不一定能找到这家店了。",
    "action": "举起酒杯，朝门口的方向虚敬了一下", "next": "pro_44_bad"
}
nodes["pro_44_bad"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我站起来，走向门口。\n\n推开门的时候，雨确实小了。冷风灌进来，吹散了我身上残留的酒味和花香。", "next": "pro_45_bad"
}
nodes["pro_45_bad"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我回头看了最后一眼。\n\n她还在吧台后面，低着头，用一块白色的绒布擦那只水晶杯。\n\n没有目送我。", "next": "end_early_leave"
}
nodes["end_early_leave"] = {
    "type": "end",
    "text": "—— 完 ——\n\n有些门，推开了就关不上了。\n\n但你选择不推开。",
    "ending_branch": "quiet", "ending_title": "擦肩而过"
}

# Good path into chapter 1
nodes["pro_42_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……欸？",
    "action": "愣了一下，像是没想到我会这么说", "next": "pro_43_good"
}
nodes["pro_43_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "哈哈。",
    "action": "低下头笑出声", "next": "pro_44_good"
}
nodes["pro_44_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "好啊。",
    "action": "从吧台下面翻出一把铜钥匙，叮叮当当地放在台面上", "next": "pro_45_good"
}
nodes["pro_45_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "楼上左手边第二间。床单是新换的，虽然可能有点霉味。",
    "action": "伸了个懒腰", "next": "pro_46_good"
}
nodes["pro_46_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "作为交换，明天你要帮我擦杯子。", "next": "pro_47_good"
}
nodes["pro_47_good"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她把钥匙推到我面前。\n\n铜制的，上面刻着葡萄藤蔓的纹样，和门上的图案一模一样。", "next": "pro_48_good"
}
nodes["pro_48_good"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "欢迎入住，亲爱的。",
    "action": "声音拖得长长的，像是从喉咙深处挤出来的叹息", "next": "pro_49_good"
}
nodes["pro_49_good"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我拿起钥匙。\n\n它在我手心里微微发烫。\n\n像是活物。",
    "sfx": "bell",
    "bg": "bg_bar_night",
    "bg_prompt": "深夜的酒吧内部全景，吧台前深红色皮质高脚凳排列，背后是多层酒瓶架，暖黄色壁灯，老旧木质吧台，复古神秘氛围，日系视觉小说背景，无人物",
    "next": "ch1_01"
}

# ============================================================
# CHAPTER 1: 酒与契约 (Day 1-2) - 日常相处，建立好感基础
# ============================================================

nodes["ch1_01"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第二天早上，我是被楼下的音乐声吵醒的。",
    "bg": "bg_guest_room",
    "bg_prompt": "复古酒吧二楼的客房，单人床铺着深绿色天鹅绒床单，木质窗框外是灰蒙蒙的天，小边桌上放着铜钥匙，日系视觉小说背景，无人物",
    "sfx": "page", "next": "ch1_02"
}
nodes["ch1_02"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "不是昨晚那首慵懒的钢琴曲。是爵士乐，萨克斯风吹得断断续续的，像是吹奏者随时会停下来喝一口。", "next": "ch1_03"
}
nodes["ch1_03"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "早啊，亲爱的！",
    "action": "趴在吧台上看楼梯的方向，见我下来后大幅度挥手",
    "bg": "bg_bar_morning",
    "bg_prompt": "清晨的酒吧内部，阳光透过脏兮兮的窗户照进来，吧台上的杯子还冒着热气，酒瓶在晨光中折射出柔和的光斑，日系视觉小说背景，无人物",
    "next": "ch1_04"
}
nodes["ch1_04"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她换了一身衣服。\n\n不再是昨晚那件哥特式黑裙，而是一件 oversized 的深灰色毛衣，袖子长得遮住了半只手。头发乱蓬蓬的，像是刚睡醒。", "next": "ch1_05"
}
nodes["ch1_05"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "怎么样？我的居家服。",
    "action": "转了个圈，毛衣下摆飘起来", "next": "ch1_06"
}
nodes["ch1_06"] = {
    "type": "choice",
    "text": "她在我面前转了个圈，尾巴从毛衣下摆探出来，晃了晃。",
    "options": [
        {"text": "很可爱", "affection": 2, "next": "ch1_07a"},
        {"text": "你平时都穿这样？", "affection": 1, "next": "ch1_07b"},
        {"text": "早餐吃什么？", "affection": 0, "next": "ch1_07c"}
    ]
}
nodes["ch1_07a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "……哈？可爱？",
    "action": "愣住，耳朵抖了一下", "next": "ch1_07a1"
}
nodes["ch1_07a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "你这个人，挺会说话嘛。",
    "action": "用手指卷着发梢", "next": "ch1_08"
}
nodes["ch1_07b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "平时？开店的时候当然要穿得正式一点啦。",
    "action": "扯了扯毛衣领口", "next": "ch1_07b1"
}
nodes["ch1_07b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "但现在又不是营业时间。", "next": "ch1_08"
}
nodes["ch1_07c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……早餐？",
    "action": "歪了歪头", "next": "ch1_07c1"
}
nodes["ch1_07c1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sweat",
    "text": "地狱酒吧不提供早餐服务。但……我可以给你倒杯酒？", "next": "ch1_08"
}
nodes["ch1_08"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她从吧台下面翻出一个铁盒子，打开来，里面是干掉的饼干和一盒不知道什么时候的速溶咖啡。", "next": "ch1_09"
}
nodes["ch1_09"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "将就一下？", "next": "ch1_10"
}
nodes["ch1_10"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "干掉的饼干嚼起来像砂纸，速溶咖啡淡得像水。但不知道为什么，这顿简陋的早餐让我放松了下来。\n\n她坐在我对面，一只脚踩在椅面上，捧着杯子看我吃。", "next": "ch1_11"
}
nodes["ch1_11"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "万魔殿的规矩，我教一下你。",
    "action": "竖起三根手指", "next": "ch1_12"
}
nodes["ch1_12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "第一，不要动吧台后面的酒。那些是我的私藏。动了的话……哼哼。",
    "action": "发出意味不明的哼笑声", "next": "ch1_13"
}
nodes["ch1_13"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "第二，晚上十一点到早上五点，吧台下方的柜子会自己打开。不要看里面。",
    "next": "ch1_14"
}
nodes["ch1_14"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她说得很认真。\n\n但我注意到她说第二条的时候，尾巴不安地拍打了一下地板。", "next": "ch1_15"
}
nodes["ch1_15"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "第三！",
    "action": "竖起第三根手指", "next": "ch1_16"
}
nodes["ch1_16"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "要叫我姐姐。",
    "action": "身体前倾，脸突然凑近", "next": "ch1_17"
}
nodes["ch1_17"] = {
    "type": "choice",
    "text": "她的脸突然离我很近，能闻到她身上淡淡的酒香和某种花的味道。",
    "options": [
        {"text": "……姐姐？", "affection": 2, "next": "ch1_18a"},
        {"text": "店主就行了吧", "affection": 0, "next": "ch1_18b"},
        {"text": "醺儿不是更适合吗", "affection": 1, "next": "ch1_18c"}
    ]
}
nodes["ch1_18a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "嗯~乖。",
    "action": "伸手揉了揉我的头发", "next": "ch1_19"
}
nodes["ch1_18b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……无趣。",
    "action": "撅了撅嘴", "next": "ch1_19"
}
nodes["ch1_18c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "醺儿啊……也行吧。但私底下要叫姐姐哦。",
    "action": "竖起手指做了个拉钩的动作", "next": "ch1_19"
}
nodes["ch1_19"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "吃过早餐，她让我帮忙整理吧台后面的杯子。\n\n万魔殿的杯子多得离谱。高脚杯、矮杯、香槟杯、奇怪的角形杯……每一只都有自己的位置，像是某种精心设计的陈列。", "next": "ch1_20"
}

# ----- Day 1 afternoon/evening -----
nodes["ch1_20"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "对了，亲爱的。",
    "action": "突然开口，手里还在擦杯子", "next": "ch1_21"
}
nodes["ch1_21"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你今晚……有空吗？", "next": "ch1_22"
}
nodes["ch1_22"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的声音比平时低了一点，擦杯子的动作也慢了下来。", "next": "ch1_23"
}
nodes["ch1_23"] = {
    "type": "choice",
    "text": "她问得很随意，但我注意到擦杯子的动作停了。",
    "options": [
        {"text": "有空，怎么了？", "affection": 1, "next": "ch1_24"},
        {"text": "你要请我喝酒？", "affection": 2, "next": "ch1_24"}
    ]
}
nodes["ch1_24"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "算是吧。",
    "action": "把擦好的杯子放回原位", "next": "ch1_25"
}
nodes["ch1_25"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "我想给你调一杯特别的。只属于今晚的限定款。", "next": "ch1_26"
}
nodes["ch1_26"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "傍晚时分，万魔殿开了灯。\n\n不是那种刺眼的白炽灯，而是昏黄的、摇曳的灯泡，每一盏都像是有自己的生命。她站在吧台后面，熟练地调配着各种颜色的酒液。", "bg": "bg_bar_evening",
    "bg_prompt": "傍晚时分的复古酒吧内部，暖黄色吊灯散发柔和光芒，吧台上摆放着各色酒瓶和调酒器具，氛围温馨神秘，日系视觉小说背景，无人物",
    "next": "ch1_27"
}
nodes["ch1_27"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "这杯叫「迷路的人」。",
    "action": "把一杯分层的酒推到我面前", "next": "ch1_28"
}
nodes["ch1_28"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "底下一层是地狱的泥，中间是雨天的雾，最上面……",
    "action": "顿了顿", "next": "ch1_29"
}
nodes["ch1_29"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "是我对你的好奇心。",
    "action": "歪了歪头", "next": "ch1_30"
}
nodes["ch1_30"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "酒的颜色确实像某种天气。最底层是暗红色的，往上渐变到灰蓝，最顶层是几乎透明的淡粉。", "next": "ch1_31"
}
nodes["ch1_31"] = {
    "type": "choice",
    "text": "她看着我，等待我的反应。",
    "options": [
        {"text": "一口喝下去", "affection": 2, "next": "ch1_32a"},
        {"text": "问她这杯酒的材料", "affection": 1, "next": "ch1_32b"},
        {"text": "说我不擅长喝酒", "affection": 0, "next": "ch1_32c"}
    ]
}
nodes["ch1_32a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……直接喝了？",
    "action": "睁大眼睛", "next": "ch1_32a1"
}
nodes["ch1_32a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "哈哈，你这个人真有意思。", "next": "ch1_33"
}
nodes["ch1_32b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "材料？秘密。",
    "action": "竖起手指抵在唇上", "next": "ch1_32b1"
}
nodes["ch1_32b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "但有些秘密，喝了就会知道。", "next": "ch1_33"
}
nodes["ch1_32c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "不擅长……",
    "action": "肩膀塌下来", "next": "ch1_32c1"
}
nodes["ch1_32c1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "那就慢慢喝。这杯酒，不会醉的。大概。", "next": "ch1_33"
}
nodes["ch1_33"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那杯酒的味道，像是把一整个雨夜浓缩进了杯子里。\n\n喝下去的时候，我眼前闪过了一些画面：深夜的街道、昏黄的灯、一个撑着破伞的身影——\n\n是我。是我走进这条巷子之前的画面。", "sfx": "chime", "next": "ch1_34"
}
nodes["ch1_34"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "看到了？",
    "action": "单手托腮看我", "next": "ch1_35"
}
nodes["ch1_35"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "这就是我的酒。不是让你醉，是让你……看见点什么。", "next": "ch1_36"
}
nodes["ch1_36"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天晚上，我们聊了很多。\n\n她说万魔殿已经开了「很久」，但客人的数量「屈指可数」。大部分时间里，她一个人对着满架子的酒发呆。", "next": "ch1_37"
}
nodes["ch1_37"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "地狱的酒吧嘛，来的都是迷路的灵魂。但他们通常喝一杯就走了。",
    "action": "晃着酒杯", "next": "ch1_38"
}
nodes["ch1_38"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "没有人愿意留下来。", "next": "ch1_39"
}
nodes["ch1_39"] = {
    "type": "choice",
    "text": "她说这话的时候，眼睛看着窗外。外面还在下雨。",
    "options": [
        {"text": "我留下来了", "affection": 2, "next": "ch1_40a"},
        {"text": "为什么他们不留下？", "affection": 1, "next": "ch1_40b"},
        {"text": "保持沉默", "affection": 0, "next": "ch1_40c"}
    ]
}
nodes["ch1_40a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……",
    "action": "愣住", "next": "ch1_40a1"
}
nodes["ch1_40a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "……笨蛋。", "next": "ch1_41"
}
nodes["ch1_40b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "因为他们怕我啊。",
    "action": "耸耸肩", "next": "ch1_40b1"
}
nodes["ch1_40b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "酒之恶魔嘛，谁会不怕呢。", "next": "ch1_41"
}
nodes["ch1_40c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "……算了。", "next": "ch1_41"
}
nodes["ch1_41"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "夜深了。她收起杯子，关掉点唱机。\n\n万魔殿陷入一种温柔的寂静，只剩下窗外的雨声和壁炉里偶尔传来的木柴爆裂声。", "next": "ch1_42"
}
nodes["ch1_42"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "晚安，亲爱的。明天也要帮我擦杯子哦。",
    "action": "站在楼梯口冲我挥手", "next": "ch1_43"
}

# ---- Day 2 ----
nodes["ch1_43"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第二天，我帮她做了很多事。\n\n擦杯子、整理酒瓶、给吧台的木头打蜡。万魔殿不大，但处处都是精心打理过的痕迹。", "bg": "bg_bar_day",
    "bg_prompt": "白天的复古酒吧内部，阳光从窗户斜射进来，空气中飘浮着尘埃粒子，吧台上的酒瓶闪闪发光，日系视觉小说背景，无人物",
    "next": "ch1_44"
}
nodes["ch1_44"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "亲爱的，这个放错了。",
    "action": "从我手里拿过一只酒杯", "next": "ch1_45"
}
nodes["ch1_45"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "水晶杯要放在最里面，矮杯放外面。这是规矩。", "next": "ch1_46"
}
nodes["ch1_46"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她教我很多东西。什么酒配什么杯子，什么温度该倒多满，什么客人喜欢坐哪个位置。\n\n虽然她说的「客人」我一个都没见过。", "next": "ch1_47"
}
nodes["ch1_47"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "等客人来了，你就知道了。",
    "action": "神秘地笑了笑", "next": "ch1_48"
}
nodes["ch1_48"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "下午的时候，我发现了一件怪事。", "next": "ch1_49"
}
nodes["ch1_49"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "吧台后面的墙上有一幅画。之前我都没注意——它被半开的酒柜门挡住了。", "next": "ch1_50"
}
nodes["ch1_50"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "画框是金色的，但已经斑驳了。画布上是某种宗教题材的绘画：一个女人站在麦田里，手里捧着金色的麦穗，头顶有光环。", "next": "ch1_51"
}
nodes["ch1_51"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "但我仔细看，发现那个女人的脸……", "sfx": "heartbeat", "next": "ch1_52"
}
nodes["ch1_52"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "别看那个。",
    "action": "从身后突然出现，声音平静", "next": "ch1_53"
}
nodes["ch1_53"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的声音很轻，但我感觉到周围的空气冷了下来。", "next": "ch1_54"
}
nodes["ch1_54"] = {
    "type": "choice",
    "text": "她站在我身后，很近。我能闻到她身上的酒味。",
    "options": [
        {"text": "对不起，我没注意", "affection": 1, "next": "ch1_55a"},
        {"text": "那幅画是什么？", "affection": 0, "next": "ch1_55b"},
        {"text": "画上的人是你吗？", "affection": 0, "next": "ch1_55c"}
    ]
}
nodes["ch1_55a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "……没事。",
    "action": "伸手把柜门推回原位", "next": "ch1_56"
}
nodes["ch1_55b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "旧画而已。挂在那里太久了，我都忘了。", "next": "ch1_56"
}
nodes["ch1_55c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……",
    "action": "沉默了几秒", "next": "ch1_55c1"
}
nodes["ch1_55c1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "怎么可能。", "next": "ch1_56"
}
nodes["ch1_56"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "好了，继续干活吧。擦完这些杯子，我请你喝好的。", "next": "ch1_57"
}
nodes["ch1_57"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天之后，我没有再去看那幅画。\n\n但她的态度有了一点微妙的变化。不是疏远，而是……更黏人了？", "next": "ch2_01"
}

# ============================================================
# CHAPTER 2: 病娇之花 (Day 3-4) - 占有欲初显，黑色秘密
# ============================================================

nodes["ch2_01"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第三天，我注意到了更多不对劲的地方。",
    "bg": "bg_guest_room",
    "bg_prompt": "复古酒吧二楼的客房，单人床铺着深绿色天鹅绒床单，木质窗框外是灰蒙蒙的天，小边桌上放着铜钥匙，日系视觉小说背景，无人物",
    "next": "ch2_02"
}
nodes["ch2_02"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "比如，我明明记得睡前把手机放在枕边，醒来时却出现在了床头柜上。\n\n比如，我晾在椅子上的外套被叠好了。\n\n比如，我半夜醒来时，听到门外有脚步声。", "next": "ch2_03"
}
nodes["ch2_03"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "早啊，亲爱的！今天是第三天了哦。",
    "action": "趴在吧台上看楼梯，尾巴晃得厉害",
    "bg": "bg_bar_morning", "next": "ch2_04"
}
nodes["ch2_04"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她今天穿了一条黑色的连衣裙，领口别着一枚银色的十字架。那条尾巴从裙摆下面伸出来，尾尖卷成了一个问号。", "next": "ch2_05"
}
nodes["ch2_05"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "我昨晚调了一杯新酒。要尝尝吗？", "next": "ch2_06"
}
nodes["ch2_06"] = {
    "type": "choice",
    "text": "她的眼睛亮亮的，像是期待已久。",
    "options": [
        {"text": "好，我试试", "affection": 2, "next": "ch2_07"},
        {"text": "昨晚的酒还没完全醒", "affection": 0, "next": "ch2_07a"}
    ]
}
nodes["ch2_07a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……是吗。",
    "action": "肩膀塌下来", "next": "ch2_07a1"
}
nodes["ch2_07a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "那就先吃早餐。饼干还有。", "next": "ch2_08"
}
nodes["ch2_07"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "很好！", "next": "ch2_07b"
}
nodes["ch2_07b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "这杯叫「偷看者」。",
    "action": "把一杯深黑色的酒推到我面前", "next": "ch2_08"
}
nodes["ch2_08"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那杯酒的颜色深得像墨汁。我犹豫了一下，还是端了起来。", "next": "ch2_09"
}
nodes["ch2_09"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "喝下去会看见「真相」哦。",
    "action": "单手托腮看我", "next": "ch2_10"
}
nodes["ch2_10"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我喝了一小口。\n\n味道……没有味道。像是喝了一口空气，但喉咙里却传来灼烧感。\n\n然后，我看见了。", "sfx": "shock", "next": "ch2_11"
}
nodes["ch2_11"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "画面里，是这间酒吧。深夜。\n\n我站在吧台后面擦杯子，但视角很奇怪——像是在从高处往下看。\n\n然后我看见了自己。睡在楼上的客房里。\n\n门被推开了。\n\n她走了进来。", "cg": True,
    "cg_prompt": "昏暗的复古酒吧二楼，粉发异瞳的少女悄悄推开客房门，月光从窗户照进来，她站在床边俯视着床上熟睡的人，表情温柔而病态，黑色尾巴在身后轻轻摇晃，日系CG插画，完整构图",
    "next": "ch2_12"
}
nodes["ch2_12"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她站在床边，很长时间没有动。\n\n只是看着。\n\n然后俯下身，嘴唇贴上我的额头——", "next": "ch2_13"
}
nodes["ch2_13"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "画面到这里突然断了。\n\n我猛地从幻觉中清醒过来，发现自己浑身是汗。", "next": "ch2_14"
}
nodes["ch2_14"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "看到了什么？",
    "action": "歪了歪头，表情平静", "next": "ch2_15"
}
nodes["ch2_15"] = {
    "type": "choice",
    "text": "她问得若无其事，仿佛刚才的画面只是我的幻觉。",
    "options": [
        {"text": "……你在晚上进过我的房间？", "affection": 1, "next": "ch2_16a"},
        {"text": "我什么都没看到", "affection": 0, "next": "ch2_16b"},
        {"text": "你为什么在看着我睡觉？", "affection": 2, "next": "ch2_16c"}
    ]
}
nodes["ch2_16a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "进过啊。",
    "action": "坦然地点头", "next": "ch2_16a1"
}
nodes["ch2_16a1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "帮你盖被子。你昨晚踢被子了。", "next": "ch2_17"
}
nodes["ch2_16b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "是吗。那就是酒劲儿不够。", "next": "ch2_17"
}
nodes["ch2_16c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……",
    "action": "愣住", "next": "ch2_16c1"
}
nodes["ch2_16c1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "因为……想确认你还在。", "next": "ch2_17"
}
nodes["ch2_17"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天剩下的时间里，她一直跟在我身边。\n\n不是那种明确的跟踪，而是……无处不在。\n\n我在擦杯子，她靠在吧台另一头看我。\n\n我去上厕所，回来发现杯子被人续满了。\n\n我靠在窗边发呆，她从背后冒出来：「在看什么？」", "next": "ch2_18"
}
nodes["ch2_18"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "晚上，我整理吧台下面的酒柜时，发现了一瓶没标签的酒。", "next": "ch2_19"
}
nodes["ch2_19"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "瓶子是磨砂玻璃的，里面装的不是液体，而是某种……黏稠的东西。黑色的，缓缓流动，像是有自己的生命。", "next": "ch2_20"
}
nodes["ch2_20"] = {
    "type": "line", "speaker": "醺儿", "emotion": "angry",
    "text": "别碰那个！",
    "action": "声音突然提高，从身后冲过来", "next": "ch2_21"
}
nodes["ch2_21"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她冲过来的速度快得不像是人类。一把从我手里夺过那瓶东西，紧紧抱在怀里。", "sfx": "shock", "next": "ch2_22"
}
nodes["ch2_22"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……对不起。",
    "action": "抱着瓶子，声音发抖", "next": "ch2_23"
}
nodes["ch2_23"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "但那个，真的不能碰。", "next": "ch2_24"
}
nodes["ch2_24"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的左手在发抖。更准确地说，是她左手掌心的那只「眼睛」在抖动——蓝色的瞳孔收缩成了一条竖线。", "next": "ch2_25"
}
nodes["ch2_25"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "好了，今天的工作到此为止。",
    "action": "把瓶子塞回柜子最深处", "next": "ch2_26"
}
nodes["ch2_26"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "上楼休息吧。明天……明天我教你调酒。", "next": "ch2_27"
}
nodes["ch2_27"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她把我推向楼梯的方向，动作轻柔但不允许拒绝。", "next": "ch2_28"
}
nodes["ch2_28"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天晚上，我做了一个梦。\n\n梦里，她站在一片金色的麦田里，穿着白色的长裙，头顶有光环。\n\n但当她转过头来时，嘴角流出了黑色的液体，冲我笑了笑：\n\n「来喝酒吧？」", "bg": "bg_dream_field",
    "bg_prompt": "金色麦田在风中摇曳，天空呈现出不自然的紫色，一位身穿白色长裙的少女站在麦田中央，背对着镜头，氛围梦幻而诡异，日系视觉小说背景，无人物",
    "next": "ch2_29"
}
nodes["ch2_29"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我惊醒了。\n\n窗外还是黑夜。\n\n但我的房门下，塞着一张纸条。", "next": "ch2_30"
}
nodes["ch2_30"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "上面用潦草的字迹写着：\n\n「不要离开我。」\n\n没有署名。\n\n但纸条的边缘，沾着一点黑色的痕迹。", "next": "ch2_29_branch"
}
nodes["ch2_29_branch"] = {
    "type": "choice",
    "text": "纸条上的字迹歪斜而潦草。我……",
    "options": [
        {"text": "去敲她的门", "affection": 1, "next": "ch2_kind"},
        {"text": "把纸条收好，继续睡", "affection": 0, "next": "ch3_01"}
    ]
}

# ============================================================
# CHAPTER 3: 丰饶与腐败 (Day 5-6) - 揭秘过去
# ============================================================

nodes["ch3_01"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第四天，气氛变了。",
    "bg": "bg_bar_morning", "next": "ch3_02"
}
nodes["ch3_02"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她不再像前几天那样总是笑着。有时候会突然安静下来，盯着墙上的某个点发呆。", "next": "ch3_03"
}
nodes["ch3_03"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "亲爱的。",
    "action": "趴在吧台上，下巴搁在手臂上", "next": "ch3_04"
}
nodes["ch3_04"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你相信神吗？", "next": "ch3_05"
}
nodes["ch3_05"] = {
    "type": "choice",
    "text": "她问得很突然，像是思考了很久才开口。",
    "options": [
        {"text": "以前不信，但遇见你之后……", "affection": 2, "next": "ch3_06a"},
        {"text": "神不是应该救人的吗？", "affection": 1, "next": "ch3_06b"},
        {"text": "不太信这些", "affection": 0, "next": "ch3_06c"}
    ]
}
nodes["ch3_06a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……笨蛋。", "next": "ch3_07"
}
nodes["ch3_06b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "救人……是啊。", "next": "ch3_07"
}
nodes["ch3_06c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "是吗。", "next": "ch3_07"
}
nodes["ch3_07"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "我给你讲个故事吧。", "next": "ch3_08"
}
nodes["ch3_08"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "很久很久以前……有个笨蛋女神。",
    "action": "晃着酒杯", "next": "ch3_09"
}
nodes["ch3_09"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "她掌管丰饶、爱和生命。人类向她祈祷，她就让庄稼丰收，让恋人相遇，让病愈的人重新站起来。", "next": "ch3_10"
}
nodes["ch3_10"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "她喜欢人类。很喜欢。觉得他们可爱、脆弱、又努力。", "next": "ch3_11"
}
nodes["ch3_11"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "但后来，祈祷变成了索取。祝福变成了诅咒。信仰变成了禁忌。", "next": "ch3_12"
}
nodes["ch3_12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "他们说她是恶魔。说她带来的丰收是毒药，说她的爱是蛊惑，说她给予的生命是不死的诅咒。", "next": "ch3_13"
}
nodes["ch3_13"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "所以她死了一次。", "next": "ch3_14"
}
nodes["ch3_14"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她说「死了一次」的时候，语气平静得像在说别人的事。", "next": "ch3_15"
}
nodes["ch3_15"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "然后从腐烂的希望里，蒸馏出了别的东西。",
    "action": "看着自己的左手", "next": "ch3_16"
}
nodes["ch3_16"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "酩酊。梦。死亡。",
    "action": "一个一个数着", "next": "ch3_17"
}
nodes["ch3_17"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "她变成了现在的我。梵·醺儿。酒之恶魔。万魔殿的店主。", "next": "ch3_18"
}
nodes["ch3_18"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她终于转过头来看着我。\n\n那双异瞳里，没有醉意。只有某种深沉的、古老的悲伤。", "next": "ch3_19"
}
nodes["ch3_19"] = {
    "type": "choice",
    "text": "她讲完了，像在等待我的审判。",
    "options": [
        {"text": "……你就是那个女神？", "affection": 1, "next": "ch3_20a"},
        {"text": "我不在乎你以前是谁", "affection": 3, "next": "ch3_20b"},
        {"text": "那你现在……快乐吗？", "affection": 2, "next": "ch3_20c"}
    ]
}
nodes["ch3_20a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "曾经是。",
    "action": "点点头", "next": "ch3_21"
}
nodes["ch3_20b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……",
    "action": "愣住", "next": "ch3_20b1"
}
nodes["ch3_20b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "……你这个人。", "next": "ch3_21"
}
nodes["ch3_20c"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "快乐？",
    "action": "重复这个词，像是在品味它的味道", "next": "ch3_20c1"
}
nodes["ch3_20c1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "……有时候。", "next": "ch3_21"
}
nodes["ch3_21"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "那幅画。你之前看到的那幅。", "next": "ch3_22"
}
nodes["ch3_22"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "是我。也不是我。是「她」。", "next": "ch3_23"
}
nodes["ch3_23"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她站起来，走向吧台后面，推开了那扇酒柜门。\n\n那幅被遮挡的画完全露了出来。\n\n画中的女神站在金色的麦浪里，面带微笑，头顶光环，手持麦穗。\n\n但那幅画旁边，还有两幅。", "next": "ch3_24"
}
nodes["ch3_24"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第二幅：同样的麦田，但庄稼枯萎了。女神跪在地上，光环碎裂，脸上是绝望的表情。\n\n第三幅：女神消失了。取而代之的是一片黑暗，黑暗中只有一个酒杯，杯底沉着什么东西。", "next": "ch3_25"
}
nodes["ch3_25"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "丰饶。腐败。酒魔。",
    "action": "指着三幅画，一个一个", "next": "ch3_26"
}
nodes["ch3_26"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "我的前生前世。", "next": "ch3_27"
}
nodes["ch3_27"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我注意到第三幅画的酒杯底部，那枚沉着的东西像是一枚钥匙。\n\n金色的钥匙。", "next": "ch3_28"
}
nodes["ch3_28"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你看见了？", "next": "ch3_29"
}
nodes["ch3_29"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……那个，是「女神碎片」。",
    "action": "垂下眼眸", "next": "ch3_30"
}
nodes["ch3_30"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "是我以前作为神的力量。被我吞下去了。", "next": "ch3_31"
}
nodes["ch3_31"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "吐不出来。也不想吐。",
    "action": "把柜门推回去", "next": "ch3_32"
}
nodes["ch3_32"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "因为吐出来的话，我可能会变回「她」。\n\n然后……就不记得你了。", "next": "ch3_33"
}
nodes["ch3_33"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她说这话的时候，声音很轻。\n\n像是怕说出来就会成真。", "next": "ch3_33_branch"
}
nodes["ch3_33_branch"] = {
    "type": "choice",
    "text": "她的声音在颤抖。我……",
    "options": [
        {"text": "我想再看看那三幅画", "affection": 1, "next": "ch3_dig"},
        {"text": "什么都不说，只是握住她的手", "affection": 2, "next": "ch3_34"}
    ]
}
nodes["ch3_34"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天晚上，她喝了很多酒。不是她平时喝的那种，而是更加烈的、深黑色的酒。\n\n我坐在她对面，看着她一杯接一杯，没有阻拦。", "next": "ch3_35"
}
nodes["ch3_35"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "亲爱的。",
    "action": "趴在吧台上，脸颊贴着桌面", "next": "ch3_36"
}
nodes["ch3_36"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "你知道吗……我一直在找一个人。", "next": "ch3_37"
}
nodes["ch3_37"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "一个命中注定的灵魂。和我绑在一起的……", "next": "ch3_38"
}
nodes["ch3_38"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "「亲爱的」。", "next": "ch3_39"
}
nodes["ch3_39"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "我等到你啦。", "action": "闭上眼睛，笑了", "next": "ch4_01"
}

# ============================================================
# CHAPTER 4: 选择与救赎 (Day 7 - Final Day)
# ============================================================

nodes["ch4_01"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "第七天，雨停了。",
    "bg": "bg_bar_morning",
    "bg_prompt": "清晨的酒吧内部，阳光透过脏兮兮的窗户照进来，吧台上的杯子还冒着热气，酒瓶在晨光中折射出柔和的光斑，日系视觉小说背景，无人物",
    "sfx": "page", "next": "ch4_02"
}
nodes["ch4_02"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "阳光从窗户照进来，灰尘在光束里跳舞。\n\n万魔殿第一次有了「早晨」的感觉。", "next": "ch4_03"
}
nodes["ch4_03"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "最后一天了呢。",
    "action": "趴在吧台上看窗外", "next": "ch4_04"
}
nodes["ch4_04"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "亲爱的，你有想过离开吗？", "next": "ch4_05"
}
nodes["ch4_05"] = {
    "type": "choice",
    "text": "她问得很轻，像是在试探什么。",
    "options": [
        {"text": "想过，但我不想走", "affection": 3, "next": "ch4_06a"},
        {"text": "这里很好", "affection": 2, "next": "ch4_06a"},
        {"text": "你希望我走吗？", "affection": 1, "next": "ch4_06b"}
    ]
}
nodes["ch4_06a"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……", "next": "ch4_07"
}
nodes["ch4_06b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "我？", "next": "ch4_06b1"
}
nodes["ch4_06b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "我不希望。但我也没有资格留住你。", "next": "ch4_07"
}
nodes["ch4_07"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "来喝一杯吧。",
    "action": "站起来，从架子上取下一只高脚杯", "next": "ch4_08"
}
nodes["ch4_08"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "最后一杯。我亲手调的。", "next": "ch4_09"
}
nodes["ch4_09"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她调酒的动作和平时不一样。很慢，很认真，像是在完成某种仪式。", "next": "ch4_10"
}
nodes["ch4_10"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "这杯酒叫「选择」。", "next": "ch4_11"
}
nodes["ch4_11"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "酒液是纯透明的。里面有一枚小小的东西在漂浮。\n\n是钥匙。铜制的，刻着葡萄藤蔓。", "sfx": "chime", "next": "ch4_12"
}
nodes["ch4_12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "喝下去。\n\n然后告诉我，你想留在这里，还是回人间。", "next": "ch4_13"
}

# ---- Branching point for all endings ----

nodes["ch4_13"] = {
    "type": "choice",
    "text": "酒杯里的钥匙在灯光下闪烁。她看着我，异瞳里映着我的影子。",
    "options": [
        {"text": "我……想留下来，永远和你在一起", "affection": 3, "next": "ch4_branch_check"},
        {"text": "我想带你一起离开这里", "affection": 2, "next": "ch4_redemption_or_check"},
        {"text": "我不想你永远是恶魔", "affection": 2, "next": "ch4_redemption_or_check"},
        {"text": "我需要时间考虑", "affection": 0, "next": "ch4_hesitate"},
        {"text": "你在骗我对吗？你只是想把我变成你的猎物", "affection": -2, "next": "ch4_accuse"},
        {"text": "让我帮你取出女神碎片", "affection": -1, "next": "ch4_pandora"},
        {"text": "你一直在利用我对吧？", "affection": -3, "next": "ch4_betrayal"}
    ]
}
nodes["ch4_redemption_or_check"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的身体僵住了。\n\n像是听到了什么不可思议的话。", "next": "ch4_branch_check"
}

# Hesitation branch -> Normal End / Bad End 1
nodes["ch4_hesitate"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……时间？",
    "action": "垂下眼眸", "next": "ch4_hesitate1"
}
nodes["ch4_hesitate1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "好。我给你时间。", "next": "ch4_hesitate2"
}
nodes["ch4_hesitate2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她收起那杯酒，放到吧台下面的柜子里。\n\n万魔殿再次安静下来。", "next": "ch4_hesitate3"
}
nodes["ch4_hesitate3"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "又过了三天。\n\n我没有做出选择。或者说，我一直在逃避选择。", "next": "ch4_hesitate4"
}
nodes["ch4_hesitate4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "喂。",
    "action": "从身后叫我", "next": "ch4_hesitate5"
}
nodes["ch4_hesitate5"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "想好了吗？", "next": "ch4_hesitate6"
}
nodes["ch4_hesitate6"] = {
    "type": "choice",
    "text": "她站在门口，逆光中看不清表情。",
    "options": [
        {"text": "我还是想离开", "affection": 0, "next": "end_normal_leave"},
        {"text": "我不知道……", "affection": 0, "next": "end_normal_leave"}
    ]
}

# Normal End: 失乐园
nodes["end_normal_leave"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "……是吗。", "next": "end_normal_leave1"
}
nodes["end_normal_leave1"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她沉默了很久。\n\n然后，从嘴里取出什么东西。\n\n是一枚钥匙。铜制的，刻着葡萄藤蔓。", "next": "end_normal_leave2"
}
nodes["end_normal_leave2"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "拿着。出门左转，一直走，就能回到那条巷子。", "action": "把钥匙塞进我手里", "next": "end_normal_leave3"
}
nodes["end_normal_leave3"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "钥匙在我手心里，冷得像冰。", "next": "end_normal_leave4"
}
nodes["end_normal_leave4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "下次再来的时候……", "next": "end_normal_leave5"
}
nodes["end_normal_leave5"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "带瓶人间的酒。地狱的库存……喝腻了。", "next": "end_normal_leave6"
}
nodes["end_normal_leave6"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的嘴角挂着笑。\n\n但我看见她的手在发抖。", "next": "end_normal_leave7"
}
nodes["end_normal_leave7"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "走吧。", "next": "end_normal_leave8"
}
nodes["end_normal_leave8"] = {
    "type": "end",
    "text": "—— Normal End：失乐园 ——\n\n门在我身后打开。\n外面的雨还没停。\n\n我走进雨里。\n没有回头。\n\n身后传来一声很轻很轻的笑。\n像是叹息。",
    "ending_branch": "normal_end", "ending_title": "失乐园"
}

# Accuse branch -> Bad End 1
nodes["ch4_accuse"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……猎物？", "next": "ch4_accuse1"
}
nodes["ch4_accuse1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "哈哈哈哈。", "next": "ch4_accuse2"
}
nodes["ch4_accuse2"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "你说对了。",
    "action": "突然收起笑容", "next": "ch4_accuse3"
}
nodes["ch4_accuse3"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的表情变了。\n\n不是慵懒，不是温柔。而是某种捕食者看到猎物的眼神。", "sfx": "shock", "next": "ch4_accuse4"
}
nodes["ch4_accuse4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "真遗憾。我本来还想多玩几天的。", "action": "舔了舔嘴唇", "next": "end_bad1"
}
nodes["end_bad1"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "最后一杯酒下肚的时候，我的胃已经没有任何知觉。\n\n她坐在对面，托着下巴看我。\n嘴角挂着笑意，黑色的液体顺着下巴滴到桌面上。\n\n「……太弱了。」\n「我还以为你会更有趣一点。」\n\n我想站起来，但腿软得像棉花。\n\n「没关系。」她走过来，指尖划过我的脸颊。\n冰冷，湿润，带着铁锈和酒精的味道。\n\n「死掉就好了。」\n「死掉的话，就再也不会离开我了。」\n\n我的眼睛开始模糊。\n\n她的脸在我眼前放大。\n异瞳里没有任何感情。\n\n「晚安，亲爱的。」\n\n黑暗。\n永恒的、酩酊的黑暗。",
    "next": "end_bad1_card"
}
nodes["end_bad1_card"] = {
    "type": "end",
    "text": "—— Bad End：永劫沉沦 ——\n\n你成为了万魔殿最忠诚的客人。\n\n永远。",
    "ending_branch": "bad_end1", "ending_title": "永劫沉沦"
}

# ---- Good affection branch check (leads to deeper chapters) ----
nodes["ch4_branch_check"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……真的？", "next": "ch4_branch_check1"
}
nodes["ch4_branch_check1"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她看了我很久。\n\n然后，黑色的液体从她的眼角滑落。不是眼泪，而是某种更加黏稠的东西。", "next": "ch4_good_or_true_branch"
}
nodes["ch4_good_or_true_branch"] = {
    "type": "choice",
    "text": "她看着我，黑色的液体滑落脸颊。",
    "options": [
        {"text": "就这样在一起就好，我不在乎你是不是恶魔", "affection": 2, "next": "ch4_good_path"},
        {"text": "但我想你不再被过去束缚", "affection": 3, "next": "ch4_redemption"}
    ]
}

# ================= DEEPER PATH: Love and Yandere =================

nodes["ch4_good_path"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "你……你知道留在这里意味着什么吗？", "next": "ch4_good1"
}
nodes["ch4_good1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "意味着你永远回不到人间。意味着你的灵魂会被烙上万魔殿的印记。意味着……", "next": "ch4_good2"
}
nodes["ch4_good2"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "你会变成我的东西。", "next": "ch4_good3"
}
nodes["ch4_good3"] = {
    "type": "choice",
    "text": "她的眼睛在颤抖。像是在期待，又像是在害怕。",
    "options": [
        {"text": "我愿意", "affection": 3, "next": "ch4_good4"},
        {"text": "只要和你在一起", "affection": 3, "next": "ch4_good4"},
        {"text": "但我不想只是「东西」", "affection": 2, "next": "ch4_good4b"}
    ]
}
nodes["ch4_good4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "……笨蛋。", "next": "ch4_good5"
}
nodes["ch4_good4b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "不只是东西？", "next": "ch4_good4b1"
}
nodes["ch4_good4b1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "……好啊。那就做我的「亲爱的」。", "next": "ch4_good5"
}

# ============ HAPPY END PATH ============
nodes["ch4_good5"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她闭上眼睛，深吸了一口气。\n\n然后，从嘴唇间吐出了什么东西。", "next": "ch4_good6"
}
nodes["ch4_good6"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "一枚碎片。金色的，形状像是一枚微缩的钥匙。\n\n碎片悬浮在空中，散发着温柔的光芒。\n\n她的身体微微摇晃了一下。", "sfx": "chime", "next": "ch4_good7"
}
nodes["ch4_good7"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "这是「女神碎片」。我的……过去。", "next": "ch4_good8"
}
nodes["ch4_good8"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "但现在，它是你的了。", "action": "让碎片飘到我面前", "next": "ch4_good9"
}
nodes["ch4_good9"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "碎片触碰到我的胸口，消失在体内。\n\n一股温暖的力量涌上来，像是被阳光拥抱。", "next": "ch4_good10"
}
nodes["ch4_good10"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "契约成立了。",
    "action": "抓住我的手，十指相扣", "next": "ch4_good11"
}
nodes["ch4_good11"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "从今天起，你是我的人了。\n\n不能反悔。不能逃跑。不能……", "next": "ch4_good12"
}
nodes["ch4_good12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "不能不爱我。", "cg": True,
    "cg_prompt": "粉发异瞳的少女与玩家在酒吧内十指相扣，她的异瞳散发着温柔的光芒，黑色尾巴缠绕在玩家手腕上，背景是暖色调的万魔殿吧台，酒瓶在柔光中闪烁，日系CG插画，温馨又带暗黑的氛围",
    "next": "ch4_good13"
}
nodes["ch4_good13"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "万魔殿的门从外面锁上了。\n\n但从里面看，这里不再像是牢笼。", "next": "ch4_good14"
}
nodes["ch4_good14"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她靠在吧台边，尾巴缠在我的手腕上。\n\n吧台后面的钟坏了，永远停在十一点五十九分。\n\n但谁在乎呢。", "next": "ch4_good15"
}
nodes["ch4_good15"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "再来一杯？", "action": "举起酒杯", "next": "ch4_good16"
}
nodes["ch4_good16"] = {
    "type": "end",
    "text": "—— Happy End：为地狱干杯 ——\n\n「你真的不后悔？」\n「和你在一起，后悔什么。」\n\n她愣了一下，然后笑了。\n\n「……那契约成立了哦。」\n「从今天起，你是万魔殿的永久住客。」\n\n「也是，」她凑近我耳边，呼吸带着酒气，\n「我唯一的，亲爱的。」\n\n吧台后面的钟坏了，永远停在十一点五十九分。\n但谁在乎呢。\n\n地狱的夜里没有星星。\n但她的眼睛里有。\n\n「再来一杯？」\n「……好啊。」\n\n玻璃杯碰撞，发出清脆的声响。\n为地狱干杯。",
    "ending_branch": "happy_end", "ending_title": "为地狱干杯"
}

# ============ TRUE END PATH (needs VERY high affection + correct choices) ============
# Alternative branch if player pushes toward redemption

nodes["ch4_redemption"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「我不想你永远是恶魔。」\n\n这句话从我嘴里脱口而出的时候，连我自己都吓了一跳。", "next": "ch4_redemption1"
}
nodes["ch4_redemption1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……什么？", "next": "ch4_redemption2"
}
nodes["ch4_redemption2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的表情变得复杂起来。像是被戳中了什么痛处。", "next": "ch4_redemption3"
}
nodes["ch4_redemption3"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "不可能了。", "next": "ch4_redemption4"
}
nodes["ch4_redemption4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "丰饶女神已经死了。我亲手杀了她。", "next": "ch4_redemption5"
}
nodes["ch4_redemption5"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我走过去，握住她的手。\n\n她的手很冷，指尖有黑色的痕迹。", "next": "ch4_redemption6"
}
nodes["ch4_redemption6"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「那就让我们杀了她第二次。」\n\n「然后，重新活一次。」", "next": "ch4_true_path"
}

nodes["ch4_true_path"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shock",
    "text": "……你疯了。", "next": "ch4_true1"
}
nodes["ch4_true1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "你根本不知道这意味着什么。", "next": "ch4_true2"
}
nodes["ch4_true2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我什么都没说，只是抱住了她。\n\n她的身体僵住了。尾巴绷得笔直。", "sfx": "heartbeat", "next": "ch4_true3"
}
nodes["ch4_true3"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "……放开。", "next": "ch4_true4"
}
nodes["ch4_true4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "放开我……", "next": "ch4_true5"
}
nodes["ch4_true5"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的声音越来越小。\n\n然后，我感觉到肩膀湿了。\n\n不是眼泪。\n\n是黑色的液体。", "next": "ch4_true6"
}
nodes["ch4_true6"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她在哭。\n\n无声地、剧烈地哭。黑色的液体从我肩膀上渗下去，像是一场墨色的雨。", "next": "ch4_true7"
}
nodes["ch4_true7"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "我不想让你死……", "next": "ch4_true8"
}
nodes["ch4_true8"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "留在这里的人类……最后都会死。\n\n灵魂被消化。成为万魔殿的一部分。", "next": "ch4_true9"
}
nodes["ch4_true9"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "我不想让你变成那样。",
    "action": "紧紧抓着我不放", "next": "ch4_true10"
}
nodes["ch4_true10"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我捧起她的脸。\n\n那双异瞳在颤抖。一粉一黑。\n\n「那就变回女神。」\n「然后我们一起离开。」", "next": "ch4_true11"
}
nodes["ch4_true11"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她深吸一口气。\n\n然后做了一个不可思议的动作。", "next": "ch4_true12"
}
nodes["ch4_true12"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她吻了我。\n\n不是温柔的吻。而是某种带着绝望和希冀的、近乎撕咬的吻。", "cg": True,
    "cg_prompt": "粉发异瞳的少女在昏暗酒吧中紧紧拥吻玩家，黑色液体从两人嘴角溢出，她的异瞳散发着金粉交织的光芒，黑色尾巴缠绕在玩家腰间，背景是破碎的酒瓶和金色光芒，日系CG插画，禁忌而神圣的氛围",
    "sfx": "heartbeat", "next": "ch4_true13"
}
nodes["ch4_true13"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "然后她推开了我。\n\n捂住嘴巴，弯下腰，剧烈地咳嗽起来。", "next": "ch4_true14"
}
nodes["ch4_true14"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "黑色的液体从她指缝间涌出。\n\n但其中，夹杂着金色的光芒。", "next": "ch4_true15"
}
nodes["ch4_true15"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……出来了。", "next": "ch4_true16"
}
nodes["ch4_true16"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她吐出了一枚碎片。\n\n比之前那枚更大，更亮。\n\n散发着纯净的金色光芒。", "sfx": "chime", "next": "ch4_true17"
}
nodes["ch4_true17"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "这是……女神碎片。",
    "action": "捧着碎片，手在发抖", "next": "ch4_true18"
}
nodes["ch4_true18"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "碎片融入她胸口的那一刻，她的身体开始发光。\n\n山羊角慢慢褪去。\n\n尾巴缩回裙底。\n\n异瞳还在，但右眼里的白色十字架变成了柔和的银色。", "next": "ch4_true19"
}
nodes["ch4_true19"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她没有变成那个画里的女神。\n\n但也不再是纯粹的恶魔。", "next": "ch4_true20"
}
nodes["ch4_true20"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "奇怪。",
    "action": "看着自己的手", "next": "ch4_true21"
}
nodes["ch4_true21"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "我感觉……既不是我，也不是她。\n\n是「我们」。", "next": "ch4_true22"
}
nodes["ch4_true22"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "万魔殿的门无声地打开了。\n\n不是通往地狱的深处。\n\n而是通往那条雨夜的小巷。", "next": "ch4_true23"
}
nodes["ch4_true23"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "外面。\n\n雨停了。\n\n天空中有星星。", "bg": "bg_starry_night",
    "bg_prompt": "雨后的城市小巷，天空晴朗布满繁星，石板路还泛着湿润的光泽，远处的城市灯火朦胧，日系视觉小说背景，无人物，清新而充满希望的氛围",
    "music": "silence", "next": "ch4_true24"
}
nodes["ch4_true24"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "回家吧，亲爱的。",
    "action": "牵起我的手", "next": "ch4_true25"
}
nodes["ch4_true25"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "……然后明天，再一起喝酒。", "next": "end_true"
}
nodes["end_true"] = {
    "type": "end",
    "text": "—— True End：重见繁星 ——\n\n她吐出了那枚碎片。\n黑色的液体混着金色的光芒从她唇角滑落。\n\n「……为什么？」\n「因为我不想让亲爱的死掉啊。」\n\n她的角慢慢褪去，尾巴也缩回裙底。\n但那双异瞳还在，一粉一黑，像永不会忘记的夜晚。\n\n「丰饶女神已经死了。」\n「但你的梵·醺儿……还可以活下去，对吧？」\n\n门打开了。\n不是通往地狱的门，而是通往人间小巷的门。\n\n外面雨停了。\n有星星。\n\n「回家吧，亲爱的。」\n「……然后明天，再一起喝酒。」",
    "ending_branch": "true_end", "ending_title": "重见繁星"
}

# ============ BAD END 2: Betrayal ============
# Trigger if player chooses accusation in later chapters

nodes["ch4_betrayal"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「你骗我。」\n\n这句话一说出口，我就知道完了。", "next": "ch4_betrayal1"
}
nodes["ch4_betrayal1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……骗你？", "next": "ch4_betrayal2"
}
nodes["ch4_betrayal2"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "哈哈。", "next": "ch4_betrayal3"
}
nodes["ch4_betrayal3"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "是啊。我骗了你。", "next": "ch4_betrayal4"
}
nodes["ch4_betrayal4"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的笑声变了。\n\n不是那种慵懒的、玩味的笑。\n\n而是某种碎裂的、歇斯底里的笑声。", "sfx": "shock", "next": "ch4_betrayal5"
}
nodes["ch4_betrayal5"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "没关系。", "next": "ch4_betrayal6"
}
nodes["ch4_betrayal6"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "没关系。",
    "action": "捧住我的脸", "next": "end_bad2"
}
nodes["end_bad2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「你骗我。」\n\n她的声音很轻，像是在自言自语。\n\n「……你答应过不会离开的。」\n\n我张了张嘴，说不出话。\n\n她的眼睛在颤抖。\n黑色的浓稠液体从眼角滑落，像眼泪，但更加黏稠。\n\n「没关系。」\n「没关系的。」\n\n她捧起我的脸，力道大得让我骨头生疼。\n\n「我会把你变成不会离开的东西。」\n「不会说话，不会背叛……」\n「只会躺在我身边，让我看着。」\n\n她的笑容很美。\n美得让人发冷。\n\n「这样你就永远都是我的了。」\n\n酒灌进喉咙的时候，我没有反抗的力气。\n\n意识消散前，最后看到的是她的眼睛。\n一粉一黑。\n像永夜的地狱里，最后两盏灯。",
    "next": "end_bad2_card"
}
nodes["end_bad2_card"] = {
    "type": "end",
    "text": "—— Bad End：甜心已死 ——\n\n你永远不会离开她了。\n\n也永远不会说话了。\n\n但她会每天给你换床单，每天给你读故事，每天问你：\n\n「亲爱的，今天想喝什么？」",
    "ending_branch": "bad_end2", "ending_title": "甜心已死"
}

# ============ BAD END 3: Pandora's Box ============
# Trigger if player tries to "force" redemption without love

nodes["ch4_pandora"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「让我帮你把碎片取出来。」\n\n我伸手去碰她的胸口。", "next": "ch4_pandora1"
}
nodes["ch4_pandora1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "angry",
    "text": "别碰我！",
    "action": "猛地推开我", "next": "ch4_pandora2"
}
nodes["ch4_pandora2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她推开的力道不像是人类。我撞上了身后的酒架，瓶子碎了一地。\n\n红色的、黑色的、金色的液体混在一起，散发着奇怪的蒸汽。", "sfx": "shock", "next": "ch4_pandora3"
}
nodes["ch4_pandora3"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "你凭什么……", "next": "ch4_pandora4"
}
nodes["ch4_pandora4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "angry",
    "text": "你凭什么决定我该是谁？", "next": "ch4_pandora5"
}
nodes["ch4_pandora5"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的身体开始颤抖。\n\n黑色和金色的光芒交织在她皮肤下，像两条互相撕咬的蛇。", "next": "ch4_pandora6"
}
nodes["ch4_pandora6"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shock",
    "text": "丰饶女神已经死了！！", "next": "ch4_pandora7"
}
nodes["ch4_pandora7"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shock",
    "text": "死在我自己手里！！", "next": "ch4_pandora8"
}
nodes["ch4_pandora8"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "万魔殿开始震动。酒瓶从架子上摔落，碎裂声此起彼伏。", "sfx": "shock", "next": "end_bad3"
}
nodes["end_bad3"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「你凭什么……」\n\n她的声音变了。\n不是慵懒的、玩味的，而是某种更加古老、更加空洞的东西。\n\n「你凭什么决定我该是谁？」\n\n她的身体开始颤抖。\n黑色和金色的光芒交织在她皮肤下，像两条互相撕咬的蛇。\n\n「丰饶女神已经死了！！」\n「死在我自己手里！！」\n\n她抱住头，山羊角发出碎裂的声音。\n\n「为什么要打开那扇门……」\n「为什么要让我想起来……」\n\n万魔殿开始震动。\n酒瓶从架子上摔落，碎裂声此起彼伏。\n\n「亲爱的。」\n她抬起头。\n\n一只眼睛是粉色的，温柔而悲伤。\n另一只眼睛漆黑一片，流着黑色的血。\n\n「对不起。」\n\n然后光芒吞没了一切。\n\n地狱的尽头，没有救赎。\n只有被遗忘的神明，和永远的酩酊。",
    "next": "end_bad3_card"
}
nodes["end_bad3_card"] = {
    "type": "end",
    "text": "—— Bad End：潘多拉的魔盒 ——\n\n万魔殿崩塌了。\n\n连同她，连同你，连同所有被遗忘的灵魂。\n\n在地狱的最深处，没有救赎。\n\n只有一枚碎裂的女神碎片，和一杯永远喝不完的酒。",
    "ending_branch": "bad_end3", "ending_title": "潘多拉的魔盒"
}

# ============================================================
# ADDITIONAL ROUTES: Mid-game branch points for deeper exploration
# ============================================================

# If player is very kind throughout ch2, can unlock true end path early
# We'll add a hidden affection check via choice at ch2 end

nodes["ch2_kind"] = {
    "type": "line", "speaker": "醺儿", "emotion": "shy",
    "text": "亲爱的。",
    "action": "在楼梯口叫住我", "next": "ch2_kind1"
}
nodes["ch2_kind1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "今晚……要不要一起睡？", "next": "ch2_kind2"
}
nodes["ch2_kind2"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她的脸在昏暗的灯光下红得厉害。\n\n不是害羞的红。而是某种病态的潮红。", "next": "ch2_kind3"
}
nodes["ch2_kind3"] = {
    "type": "choice",
    "text": "她的尾巴在身后紧张地打着圈。",
    "options": [
        {"text": "好", "affection": 3, "next": "ch2_kind4"},
        {"text": "你没事吧？", "affection": 1, "next": "ch2_kind4b"}
    ]
}
nodes["ch2_kind4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "happy",
    "text": "……嗯。", "next": "ch2_kind5"
}
nodes["ch2_kind4b"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "我没事……", "next": "ch2_kind5"
}
nodes["ch2_kind5"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "那天晚上，她睡在我的旁边。\n\n不是同一张床。她打地铺。\n\n但我能感觉到她的目光。\n\n一整夜。", "next": "ch3_01"
}

# Alternative path from ch3 if player presses about the paintings
nodes["ch3_dig"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "「那三幅画……我想再看看。」", "next": "ch3_dig1"
}
nodes["ch3_dig1"] = {
    "type": "line", "speaker": "醺儿", "emotion": "surprised",
    "text": "……", "next": "ch3_dig2"
}
nodes["ch3_dig2"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "好。", "next": "ch3_dig3"
}
nodes["ch3_dig3"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "她推开了酒柜。\n\n三幅画完全展露出来。", "next": "ch3_dig4"
}
nodes["ch3_dig4"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "这幅画叫《丰饶女神》。", "action": "指着第一幅", "next": "ch3_dig5"
}
nodes["ch3_dig5"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sigh",
    "text": "这幅画叫《腐败》。", "action": "指着第二幅", "next": "ch3_dig6"
}
nodes["ch3_dig6"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "这幅画叫《酒魔》。", "action": "指着第三幅", "next": "ch3_dig7"
}
nodes["ch3_dig7"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我注意到第三幅画的酒杯底部，那枚金色的钥匙更加清晰了。\n\n它散发着光芒，像是在呼吸。", "next": "ch3_dig8"
}
nodes["ch3_dig8"] = {
    "type": "line", "speaker": "醺儿", "emotion": "question",
    "text": "你……看见了？", "next": "ch3_dig9"
}
nodes["ch3_dig9"] = {
    "type": "line", "speaker": "旁白", "narration": True,
    "text": "我点点头。", "next": "ch3_dig10"
}
nodes["ch3_dig10"] = {
    "type": "line", "speaker": "醺儿", "emotion": "sad",
    "text": "那是「母神之钥」。",
    "action": "垂下眼眸", "next": "ch3_dig11"
}
nodes["ch3_dig11"] = {
    "type": "line", "speaker": "醺儿", "emotion": "normal",
    "text": "打开万魔殿大门的钥匙之一。", "next": "ch3_dig12"
}
nodes["ch3_dig12"] = {
    "type": "line", "speaker": "醺儿", "emotion": "smile",
    "text": "另外两把是黄金之钥和白银之钥。\n\n黄金之钥是勇气。\n白银之钥是信任。\n母神之钥是……", "next": "ch3_dig13"
}
nodes["ch3_dig13"] = {
    "type": "line", "speaker": "醺儿", "emotion": "love",
    "text": "色欲。", "action": "脸颊微红", "next": "ch3_34"
}

print(f"All chapters done: {len(nodes)} nodes")

# Save complete story
story["nodes"] = nodes
with open("data/plugin_data/galgame/stories/drunken_femme.json", "w", encoding="utf-8") as f:
    json.dump(story, f, ensure_ascii=False, indent=2)

print("Saved to data/plugin_data/galgame/stories/drunken_femme.json")
print(f"Total nodes: {len(nodes)}")

# Verify
with open("data/plugin_data/galgame/stories/drunken_femme.json", "r", encoding="utf-8") as f:
    data = json.load(f)
print(f"Verified: {len(data['nodes'])} nodes loaded successfully")


