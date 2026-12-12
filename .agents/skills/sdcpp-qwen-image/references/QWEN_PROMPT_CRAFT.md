# Qwen prompt craft (local)

Vocabulary distilled from [qwen-image-2.1-prompter cheat_sheet](https://github.com/iamyoki/qwen-image-2.1-skill).

## Medium (always pick one)

photograph, poster, product packshot, logo mark, illustration, portrait, editorial, infographic, close-up

## Style (optical traits, not hype)

photorealistic, cinematic, documentary, macro, soft studio, flat-vector, hand-drawn sketch, isometric 3D

## Materials

brushed steel, frosted glass, coarse linen, weathered wood, matte cardstock, anodized aluminum, condensation droplets

## Lighting (one sentence)

soft diffused daylight; three-point softbox; warm golden-hour from the left; cool blue twilight; rim light; single spotlight

## Spatial anchors (2–6 is enough for turbo)

in the centre; along the left edge; across the lower third; receding into the background; angled toward the camera

## Size mapping → tool `size`

| Intent | size |
|---|---|
| Square / logo / avatar | `1024x1024` |
| Landscape / banner | `1280x720` |
| Portrait / story | `720x1280` |

Do not write pixel numbers into the prompt text.

## Anti-patterns

Danbooru tag dumps; watermark/signature requests; stacking both image engines; empty quality spam.
