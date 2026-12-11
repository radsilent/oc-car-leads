#!/usr/bin/env bash
# Render a free 15 second vertical (1080x1920) reel for Reels, TikTok and Shorts with ffmpeg.
# Usage: bash scripts/make-reel.sh "YOURNAME" [output.mp4]
# The audio track is silent on purpose: add a trending song inside the app when posting.
set -euo pipefail
NAME="${1:-OC CAR HELP}"
OUT="${2:-reel.mp4}"
CARDS=(
  "Shopping for a car\nin the OC?"
  "Don't face the\ndealer alone."
  "I search every lot from\nCosta Mesa to Irvine\nfor the best price."
  "Tell me the car\nand your budget.\nI do the haggling."
)
CTA='DM me "CAR" to start'

command -v ffmpeg >/dev/null || { echo "ffmpeg is required (apt install ffmpeg)"; exit 1; }
FONT="$(fc-match -f '%{file}' 'sans:bold')"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
for i in "${!CARDS[@]}"; do printf "${CARDS[$i]}" > "$TMP/c$i.txt"; done
printf '%s' "$NAME" > "$TMP/name.txt"; printf '%s' "$CTA" > "$TMP/cta.txt"

fade(){ echo "alpha='if(lt(t,$1),0,if(lt(t,$1+0.4),(t-$1)/0.4,if(lt(t,$2-0.4),1,if(lt(t,$2),($2-t)/0.4,0))))'"; }
text(){ # file start end size y [extra]
  echo "drawtext=fontfile=$FONT:textfile=$1:fontsize=$4:fontcolor=white:line_spacing=18:text_align=C:x=(w-text_w)/2:y=$5:shadowcolor=black@0.55:shadowx=4:shadowy=5:$(fade "$2" "$3")${6:-}"; }

VF="[0]format=rgba[bg];[1]format=rgba,geq=r='255':g='225':b='150':a='if(lt(hypot(X-540,Y-1500),260),235,if(lt(hypot(X-540,Y-1500),330),(330-hypot(X-540,Y-1500))*3.3,0))'[sun];"
VF+="[bg][sun]overlay=0:'200-t*14'[s];[s]drawbox=x=0:y=1560:w=1080:h=360:color=0x1b1035@0.92:t=fill,drawbox=x=0:y=1556:w=1080:h=6:color=0xffb347@0.9:t=fill,"
VF+="drawbox=x='mod(1080-t*420,1300)-220':y=1730:w=160:h=14:color=white@0.8:t=fill,drawbox=x='mod(1080-t*420+650,1300)-220':y=1730:w=160:h=14:color=white@0.8:t=fill,"
VF+="$(text "$TMP/c0.txt" 0.2 3.2 104 "'(h-text_h)/2-260+12*sin(t*3)'"),"
VF+="$(text "$TMP/c1.txt" 3.2 6.2 104 '(h-text_h)/2-260'),"
VF+="$(text "$TMP/c2.txt" 6.2 9.6 80 '(h-text_h)/2-260'),"
VF+="$(text "$TMP/c3.txt" 9.6 12.6 92 '(h-text_h)/2-260'),"
VF+="$(text "$TMP/name.txt" 12.6 15.1 86 '(h-text_h)/2-330' ':box=1:boxcolor=0x1b1035@0.85:boxborderw=28'),"
VF+="$(text "$TMP/cta.txt" 13.1 15.1 70 '(h-text_h)/2-170'),format=yuv420p"

ffmpeg -y -hide_banner -loglevel error \
  -f lavfi -i "gradients=s=1080x1920:d=15:r=30:c0=0x2b1055:c1=0xff7b54:c2=0xffb347:x0=540:y0=0:x1=540:y1=1920:nb_colors=3:speed=0.004:seed=7" \
  -f lavfi -i "color=c=black@0:s=1080x1920:d=15:r=30" -f lavfi -i "anullsrc=r=44100:cl=stereo" \
  -filter_complex "$VF" -map 2:a -t 15 -c:v libx264 -preset medium -crf 20 -c:a aac -shortest "$OUT"
echo "Wrote $OUT"
