# Danbooru common tags (WAI / Illustrious)

Hybrid prompt: English Danbooru tags + one short EN scene sentence. Then call `generate_image_anime` (native tool), with short `negative_prompt` for excludes.

**Search ≤2 times** via `search_danbooru_tags(query)`. Missing word → scene sentence, not more search.

## Critical RU ambiguities

| User said | Correct tags | Wrong |
|---|---|---|
| ножницы (секс / поза) | `tribadism`, often with `yuri`, `2girls` | `scissors` + `haircut` |
| ножницы (стрижка) | `scissors`, `getting haircut` | `tribadism` |
| 69 | `69` | mix with unrelated poses |
| раком | `doggy style` / `from behind` | — |
| наездница | `cowgirl position` | — |
| поводок | `leash`, `collar` | — |
| шлепки / шлёпанье | `spanking`, `ass slap` / scene sentence for breast slap | — |

Pick **one** primary sex pose.

## Rating (pick one)

`general`, `sensitive`, `nsfw`, `explicit`

## Subject / count

`1girl`, `1boy`, `2girls`, `2boys`, `multiple girls`, `solo`, `duo`, `group`, `yuri`, `yaoi`

## Age / maturity (adults only)

`mature female`, `mature male`, `aged up`  
Never: `loli`, `shota`, `child`, `underage`, young ages.

## Body / figure

`slim`, `curvy`, `wide hips`, `thick thighs`, `large breasts`, `medium breasts`, `small breasts`, `abs`, `muscular`, `long legs`, `navel`

## Hair / eyes

Colors: `blonde hair`, `brown hair`, `black hair`, `white hair`, `silver hair`, `red hair`, `blue hair`, `pink hair`, `purple hair`, `green hair`  
Style: `long hair`, `short hair`, `very long hair`, `ponytail`, `twintails`, `braid`, `bun`, `bangs`  
Eyes: `blue eyes`, `brown eyes`, `red eyes`, `green eyes`, `purple eyes`, `heterochromia`  
Face: `smile`, `grin`, `blush`, `looking at viewer`, `looking away`, `parted lips`, `tongue out`, `ahegao` (explicit)

## Clothes

`dress`, `skirt`, `shirt`, `blouse`, `jacket`, `hoodie`, `sweater`, `jeans`, `shorts`, `stockings`, `thighhighs`, `pantyhose`, `boots`, `high heels`  
`school uniform`, `suit`, `office lady`, `kimono`, `lingerie`, `bra`, `panties`, `bikini`  
State: `nude`, `completely nude`, `topless`, `bottomless`, `clothes lift`, `skirt lift`, `open clothes`

## NSFW acts (nsfw/explicit)

`sex`, `vaginal`, `anal`, `oral`, `fellatio`, `cunnilingus`, `paizuri`, `handjob`, `fingering`, `69`  
`cum`, `cum on body`, `cum in pussy`, `cum in mouth`, `orgasm`  
`spanking`, `bdsm`, `bondage`

## Sex positions (ONE primary)

`missionary`, `doggy style`, `cowgirl position`, `reverse cowgirl position`, `from behind`, `standing sex`, `against wall`, `mating press`, `tribadism`, `facesitting`, `spooning`

## Pose / framing (non-sex)

`standing`, `sitting`, `lying`, `on back`, `on side`, `kneeling`, `all fours`, `leaning forward`, `on couch`, `on bed`  
`from above`, `from below`, `from side`, `cowboy shot`, `portrait`, `upper body`, `full body`, `close-up`

## Setting

`indoors`, `outdoors`, `bedroom`, `living room`, `bathroom`, `shower`, `beach`, `office`, `classroom`, `cafe`, `night`, `evening`, `sunset`, `rain`  
`simple background`, `detailed background`

## Props / BDSM

`cellphone`, `smartphone`, `talking on phone`, `sofa`, `lamp`  
`leash`, `collar`, `handcuffs`, `rope`, `gag`, `blindfold`  
`scissors` (hair tool only), `getting haircut`

## Excludes (`negative_prompt`)

Short list only. Default covers quality + minors + `signature, watermark, text, artist name, username`.  
Never put those in the **positive** prompt (they draw captions on the image).  
Scene examples: `1boy, penis, scissors, haircut, censored, bar censor`.

## Composition recipe

1. maturity + count (`mature female, 2girls, yuri`)
2. hair / eyes / body
3. clothes or nude
4. **one** pose/act
5. setting + props
6. rating (`nsfw` / `explicit`)
7. optional: `masterpiece, best quality`
8. **EN scene sentence** for who-does-what

### Examples

User: «две синеволосые, поза ножниц, explicit»  
`mature female, 2girls, yuri, blue hair, nude, sex, tribadism, on couch, living room, indoors, evening, explicit, masterpiece, best quality. Two adult women scissoring on a living-room couch in the evening.`

User: «стрижка ножницами на диване»  
`mature female, 1girl, blue hair, scissors, getting haircut, sitting, on couch, living room, indoors, evening, general. Adult woman getting a haircut with scissors while sitting on a couch.`

User: «поводок + телефон + шлепок по груди»  
Tags: `leash, collar, cellphone, talking on phone, spanking` + sentence: `She holds a leash and slaps the other woman's breast while talking on a phone.`
