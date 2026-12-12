# Qwen prompt patterns (ads / product / logo / scene)

Natural-language prompts for `generate_image_qwen`. One subject, one camera, no Danbooru tags.

## Ad / campaign hero

EN: `Clean product advertising photo of {product}, soft studio lighting, centered composition, brand-ready, no watermark, no text overlay, shallow depth of field`

RU idea → EN prompt: «Реклама AdamantAgent» →
`Modern AI assistant product ad hero shot, sleek abstract interface glow, confident tech mood, dark studio backdrop with soft rim light, no logos, no watermark, no readable UI text`

## Product / packshot

`Studio packshot of {object} on a seamless {color} background, three-point softbox lighting, crisp edges, commercial catalog style, no hands, no watermark`

## Logo / mark (icon only)

`Minimal flat vector-style logo mark for {brand idea}, simple geometric shape, high contrast, centered on plain background, no tiny text, no watermark`

## Scene / lifestyle

`Cinematic photo of {scene}, natural light, wide establishing shot, realistic materials, calm color grade, no watermark, no caption text`

## Portrait / character (realistic, not anime)

`Photorealistic portrait of {who}, {age vibe}, {wardrobe}, soft window light, shallow depth of field, magazine cover framing, no watermark`

## Short RU → EN mapping tips

| User (RU) | Put in prompt |
|---|---|
| реклама / баннер | advertising hero / campaign still, no text overlay |
| логотип | minimal logo mark, plain background |
| продукт / товар | studio packshot, seamless background |
| атмосфера / сцена | cinematic scene, establishing shot |
| портрет | photorealistic portrait (not anime) |

After the image tool succeeds, write the **ad/caption text in chat** — do not bake long copy into the image prompt.
