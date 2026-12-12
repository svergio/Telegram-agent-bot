# Danbooru tag glossary (searchable)

Format per line (search by EN or RU keywords):

`tag` | category | EN: … | RU: … | aliases: …

Rules for the model:
- Prefer tags from this glossary. If unsure — call `search_danbooru_tags(query)` at most twice, then generate.
- Prompt = tags + one short EN scene sentence. Excludes go in `negative_prompt`.
- One primary sex pose per prompt (do not stack missionary + doggy + scissors).
- Ambiguous Russian: «ножницы» (sex) → `tribadism` / `yuri`, NOT haircut `scissors` unless user means cutting hair.
- Adults only: start with `mature female` / `mature male`. Never loli/shota/child.

## Ambiguous RU → tag

`ножницы (секс / поза)` → `tribadism` (aliases: scissors pose NSFW)  
`ножницы (стрижка)` → `scissors`, `hair cutting`, `getting haircut`  
`69` → `69`  
`наездница` → `cowgirl position`  
`раком / сзади` → `doggy style`, `from behind`  
`миссионерская` → `missionary`  
`юрий / две девушки секс` → `yuri`, `2girls`, plus act/pose  
`яой` → `yaoi`, `2boys`  
`телефон` → `cellphone`, `smartphone`, `phone`  
`на диване` → `on couch`, `sofa`  
`поводок` → `leash`, `collar`  
`ошейник` → `collar`  
`шлепки / шлёпанье / spank` → `spanking`, `ass slap` (breast slap → EN sentence)  
`наручники` → `handcuffs`  
`верёвка / бондаж` → `bondage`, `rope`

## Rating

`general` | rating | EN: safe / SFW | RU: безопасно | aliases:  
`sensitive` | rating | EN: mildly suggestive | RU: слегка откровенно | aliases:  
`nsfw` | rating | EN: not safe for work | RU: 18+ без hardcore акцента | aliases:  
`explicit` | rating | EN: explicit sex / genitals | RU: явный секс / гениталии | aliases: 

## Count / subject

`1girl` | count | EN: one female subject | RU: одна девушка | aliases:  
`1boy` | count | EN: one male subject | RU: один парень | aliases:  
`2girls` | count | EN: two females | RU: две девушки | aliases:  
`2boys` | count | EN: two males | RU: два парня | aliases:  
`multiple girls` | count | EN: three or more females | RU: несколько девушек | aliases:  
`solo` | count | EN: alone in frame | RU: одна в кадре | aliases:  
`duo` | count | EN: two characters | RU: двое | aliases:  
`group` | count | EN: group scene | RU: группа | aliases:  
`yuri` | relationship | EN: female/female romance or sex | RU: юрий (девушка+девушка) | aliases: girls love  
`yaoi` | relationship | EN: male/male romance or sex | RU: яой | aliases: boys love  

## Maturity (adults only)

`mature female` | maturity | EN: adult woman | RU: взрослая женщина | aliases: adult woman  
`mature male` | maturity | EN: adult man | RU: взрослый мужчина | aliases:  
`aged up` | maturity | EN: character depicted as adult | RU: состаренный до взрослого | aliases:  

## Body

`slim` | body | EN: slim build | RU: стройная | aliases:  
`curvy` | body | EN: curvy figure | RU: пышные формы | aliases:  
`wide hips` | body | EN: wide hips | RU: широкие бёдра | aliases:  
`thick thighs` | body | EN: thick thighs | RU: толстые бёдра | aliases:  
`large breasts` | body | EN: large breasts | RU: большая грудь | aliases: big breasts  
`medium breasts` | body | EN: medium breasts | RU: средняя грудь | aliases:  
`small breasts` | body | EN: small breasts | RU: маленькая грудь | aliases:  
`abs` | body | EN: abdominal muscles | RU: кубики пресса | aliases:  
`muscular` | body | EN: muscular | RU: мускулистый | aliases:  
`navel` | body | EN: belly button visible | RU: пупок | aliases:  
`ass` | body | EN: buttocks focus | RU: попа / акцент на ягодицы | aliases:  
`nipples` | body | EN: nipples visible | RU: соски видны | aliases:  
`pussy` | body | EN: female genitals | RU: вагина (explicit) | aliases:  
`penis` | body | EN: male genitals | RU: пенис (explicit) | aliases:  

## Hair / eyes

`long hair` | hair | EN: long hair | RU: длинные волосы | aliases:  
`short hair` | hair | EN: short hair | RU: короткие волосы | aliases:  
`very long hair` | hair | EN: very long hair | RU: очень длинные | aliases:  
`ponytail` | hair | EN: ponytail | RU: хвост | aliases:  
`twintails` | hair | EN: twin tails | RU: два хвостика | aliases:  
`braid` | hair | EN: braid | RU: коса | aliases:  
`bangs` | hair | EN: bangs | RU: чёлка | aliases:  
`blonde hair` | hair | EN: blonde | RU: блонд | aliases:  
`brown hair` | hair | EN: brown hair | RU: каштановые | aliases:  
`black hair` | hair | EN: black hair | RU: чёрные волосы | aliases:  
`white hair` | hair | EN: white hair | RU: белые волосы | aliases:  
`silver hair` | hair | EN: silver hair | RU: серебристые | aliases:  
`red hair` | hair | EN: red hair | RU: рыжие | aliases:  
`blue hair` | hair | EN: blue hair | RU: синие / голубые волосы | aliases:  
`pink hair` | hair | EN: pink hair | RU: розовые волосы | aliases:  
`purple hair` | hair | EN: purple hair | RU: фиолетовые волосы | aliases:  
`green hair` | hair | EN: green hair | RU: зелёные волосы | aliases:  
`blue eyes` | eyes | EN: blue eyes | RU: голубые глаза | aliases:  
`brown eyes` | eyes | EN: brown eyes | RU: карие глаза | aliases:  
`red eyes` | eyes | EN: red eyes | RU: красные глаза | aliases:  
`green eyes` | eyes | EN: green eyes | RU: зелёные глаза | aliases:  
`purple eyes` | eyes | EN: purple eyes | RU: фиолетовые глаза | aliases:  
`heterochromia` | eyes | EN: different eye colors | RU: разноцветные глаза | aliases:  

## Expression

`smile` | face | EN: smile | RU: улыбка | aliases:  
`grin` | face | EN: grin | RU: ухмылка | aliases:  
`blush` | face | EN: blushing | RU: румянец | aliases:  
`looking at viewer` | face | EN: looking at camera | RU: смотрит в камеру | aliases:  
`looking away` | face | EN: looking away | RU: смотрит в сторону | aliases:  
`parted lips` | face | EN: parted lips | RU: приоткрытый рот | aliases:  
`tongue out` | face | EN: tongue out | RU: язык наружу | aliases:  
`ahegao` | face | EN: orgasm face (explicit) | RU: ахегао | aliases:  

## Clothes

`dress` | clothes | EN: dress | RU: платье | aliases:  
`skirt` | clothes | EN: skirt | RU: юбка | aliases:  
`shirt` | clothes | EN: shirt | RU: рубашка | aliases:  
`blouse` | clothes | EN: blouse | RU: блузка | aliases:  
`jacket` | clothes | EN: jacket | RU: куртка | aliases:  
`hoodie` | clothes | EN: hoodie | RU: худи | aliases:  
`sweater` | clothes | EN: sweater | RU: свитер | aliases:  
`jeans` | clothes | EN: jeans | RU: джинсы | aliases:  
`shorts` | clothes | EN: shorts | RU: шорты | aliases:  
`stockings` | clothes | EN: stockings | RU: чулки | aliases:  
`thighhighs` | clothes | EN: thigh-highs | RU: гольфы выше колена | aliases:  
`pantyhose` | clothes | EN: pantyhose | RU: колготки | aliases:  
`boots` | clothes | EN: boots | RU: сапоги | aliases:  
`high heels` | clothes | EN: high heels | RU: каблуки | aliases:  
`school uniform` | clothes | EN: school uniform | RU: школьная форма | aliases:  
`suit` | clothes | EN: business suit | RU: костюм | aliases:  
`office lady` | clothes | EN: office lady outfit vibe | RU: офисный стиль | aliases:  
`kimono` | clothes | EN: kimono | RU: кимоно | aliases:  
`lingerie` | clothes | EN: lingerie | RU: нижнее бельё эротическое | aliases:  
`bra` | clothes | EN: bra | RU: бюстгальтер | aliases:  
`panties` | clothes | EN: panties | RU: трусики | aliases:  
`bikini` | clothes | EN: bikini | RU: бикини | aliases:  
`nude` | clothes | EN: nude | RU: обнажённая | aliases:  
`completely nude` | clothes | EN: fully nude | RU: полностью голая | aliases:  
`topless` | clothes | EN: topless | RU: топлесс | aliases:  
`bottomless` | clothes | EN: no bottoms | RU: без низа | aliases:  
`clothes lift` | clothes | EN: clothes lifted | RU: одежда приподнята | aliases:  
`skirt lift` | clothes | EN: skirt lifted | RU: юбка приподнята | aliases:  
`open clothes` | clothes | EN: open clothes | RU: распахнутая одежда | aliases:  

## Props / objects / BDSM

`cellphone` | prop | EN: mobile phone | RU: мобильный телефон | aliases: smartphone, phone  
`talking on phone` | prop | EN: talking on phone | RU: говорит по телефону | aliases:  
`scissors` | prop | EN: cutting scissors (tool) | RU: ножницы как инструмент (стрижка) | aliases: hair cutting  
`getting haircut` | prop | EN: receiving a haircut | RU: стрижется | aliases: haircut  
`sofa` | prop | EN: sofa / couch furniture | RU: диван | aliases: couch  
`on couch` | pose | EN: sitting/lying on couch | RU: на диване | aliases:  
`bed` | prop | EN: bed | RU: кровать | aliases:  
`on bed` | pose | EN: on bed | RU: на кровати | aliases:  
`lamp` | prop | EN: lamp | RU: лампа | aliases:  
`leash` | prop | EN: leash / lead | RU: поводок | aliases: lead, pet play leash  
`collar` | prop | EN: collar | RU: ошейник | aliases: choker (if collar play)  
`handcuffs` | prop | EN: handcuffs | RU: наручники | aliases:  
`rope` | prop | EN: rope bondage | RU: верёвка | aliases:  
`bondage` | act | EN: bondage | RU: бондаж | aliases: bdsm  
`gag` | prop | EN: mouth gag | RU: кляп | aliases:  
`blindfold` | prop | EN: blindfold | RU: повязка на глаза | aliases:  
`spanking` | act | EN: spanking | RU: шлепки / порка | aliases: slap ass, spank  
`ass slap` | act | EN: slap on buttocks | RU: шлепок по попе | aliases:  
`breast grab` | act | EN: grabbing breast | RU: хватает грудь | aliases:  
`bdsm` | act | EN: BDSM scene | RU: БДСМ | aliases:  

## Non-sex poses / framing

`standing` | pose | EN: standing | RU: стоит | aliases:  
`sitting` | pose | EN: sitting | RU: сидит | aliases:  
`lying` | pose | EN: lying down | RU: лежит | aliases:  
`on back` | pose | EN: lying on back | RU: на спине | aliases:  
`on side` | pose | EN: lying on side | RU: на боку | aliases:  
`kneeling` | pose | EN: kneeling | RU: на коленях | aliases:  
`all fours` | pose | EN: on all fours | RU: на четвереньках | aliases:  
`leaning forward` | pose | EN: leaning forward | RU: наклоняется вперёд | aliases:  
`spread legs` | pose | EN: legs spread | RU: ноги разведены | aliases:  
`from above` | framing | EN: high angle | RU: сверху | aliases:  
`from below` | framing | EN: low angle | RU: снизу | aliases:  
`from side` | framing | EN: side view | RU: сбоку | aliases:  
`cowboy shot` | framing | EN: thighs-up framing | RU: кадр с бёдер | aliases:  
`portrait` | framing | EN: portrait | RU: портрет | aliases:  
`upper body` | framing | EN: upper body | RU: по пояс | aliases:  
`full body` | framing | EN: full body | RU: в полный рост | aliases:  
`close-up` | framing | EN: close-up | RU: крупный план | aliases:  

## Sex acts

`sex` | act | EN: intercourse / sex scene | RU: секс (общий тег) | aliases:  
`vaginal` | act | EN: vaginal sex | RU: вагинальный секс | aliases:  
`anal` | act | EN: anal sex | RU: анальный секс | aliases:  
`oral` | act | EN: oral sex | RU: оральный секс | aliases:  
`fellatio` | act | EN: blowjob | RU: минет | aliases:  
`cunnilingus` | act | EN: oral on female | RU: куннилингус | aliases:  
`paizuri` | act | EN: breast sex | RU: между грудей | aliases:  
`handjob` | act | EN: handjob | RU: руками | aliases:  
`fingering` | act | EN: fingering | RU: пальцами | aliases:  
`69` | act | EN: sixty-nine mutual oral | RU: поза 69 | aliases: sixtynine  
`cum` | act | EN: semen | RU: сперма | aliases:  
`cum on body` | act | EN: cum on body | RU: сперма на теле | aliases:  
`cum in pussy` | act | EN: creampie | RU: внутрь | aliases:  
`cum in mouth` | act | EN: cum in mouth | RU: в рот | aliases:  
`orgasm` | act | EN: orgasm | RU: оргазм | aliases:  

## Sex positions (pick ONE primary)

`missionary` | pose-sex | EN: missionary | RU: миссионерская | aliases:  
`doggy style` | pose-sex | EN: doggy style | RU: раком | aliases:  
`cowgirl position` | pose-sex | EN: cowgirl / riding | RU: наездница | aliases: girl on top  
`reverse cowgirl position` | pose-sex | EN: reverse cowgirl | RU: наездница спиной | aliases:  
`from behind` | pose-sex | EN: from behind | RU: сзади | aliases:  
`standing sex` | pose-sex | EN: standing sex | RU: стоя | aliases:  
`against wall` | pose-sex | EN: sex against wall | RU: у стены | aliases:  
`mating press` | pose-sex | EN: folded missionary press | RU: mating press | aliases:  
`tribadism` | pose-sex | EN: scissors / vulva-to-vulva rubbing (yuri) | RU: поза ножниц (лесбийский секс) | aliases: scissors (NSFW), scissoring  
`facesitting` | pose-sex | EN: sitting on face | RU: сидит на лице | aliases:  
`spooning` | pose-sex | EN: spooning sex | RU: ложечкой | aliases:  

## Setting

`indoors` | setting | EN: indoors | RU: в помещении | aliases:  
`outdoors` | setting | EN: outdoors | RU: на улице | aliases:  
`bedroom` | setting | EN: bedroom | RU: спальня | aliases:  
`living room` | setting | EN: living room | RU: гостиная | aliases:  
`bathroom` | setting | EN: bathroom | RU: ванная | aliases:  
`shower` | setting | EN: shower | RU: душ | aliases:  
`beach` | setting | EN: beach | RU: пляж | aliases:  
`office` | setting | EN: office | RU: офис | aliases:  
`classroom` | setting | EN: classroom | RU: класс | aliases:  
`cafe` | setting | EN: cafe | RU: кафе | aliases:  
`night` | setting | EN: night | RU: ночь | aliases:  
`evening` | setting | EN: evening | RU: вечер | aliases:  
`sunset` | setting | EN: sunset | RU: закат | aliases:  
`rain` | setting | EN: rain | RU: дождь | aliases:  
`simple background` | setting | EN: simple bg | RU: простой фон | aliases:  
`detailed background` | setting | EN: detailed bg | RU: детальный фон | aliases:  

## Quality (optional short tail)

`masterpiece` | quality | EN: quality booster | RU: качество | aliases:  
`best quality` | quality | EN: quality booster | RU: лучшее качество | aliases:  
