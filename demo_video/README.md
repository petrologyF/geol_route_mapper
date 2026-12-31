# GRM demo video

Silent tutorial video of GeolRouteMapper (1920x1080, 30 fps, about 59 s), built with Remotion from screenshots of QGIS.

- `public/frames/`: screenshots of each step and the print layout. `public/ui_targets.json`: click rectangles in image pixels.
- `src/script.ts`: captions and timing. `src/Demo.tsx`: cursor, click effects, title and ending.
- The background map is GSI tiles and the geology is synthetic; keep the credit on the ending screen.

```
npm ci
npx remotion render GrmDemo out/grm_demo.mp4 --codec=h264 --crf=25 --pixel-format=yuv420p --image-format=png --x264-preset=veryslow --muted
```

`grm_demo.gif` is shown in the top-level READMEs. Rebuild it after rendering:

```
ffmpeg -i out/grm_demo.mp4 -vf "fps=8,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle" -loop 0 grm_demo.gif
```
