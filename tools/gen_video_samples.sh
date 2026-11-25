#!/bin/sh
# Regenerates tests/samples/video/* (tiny clips, a few KB each). Needs ffmpeg with libx264/libvpx/libopus/libmp3lame.
set -e
cd "$(dirname "$0")/../tests/samples/video"
F="-loglevel error -y"
V="-f lavfi -i testsrc=size=64x48:rate=10:duration=1"
A="-f lavfi -i sine=f=440:d=1"
ffmpeg $F $V $A -c:v libx264 -g 5 -pix_fmt yuv420p -c:a aac -b:a 32k -metadata title="A2T Clip" -metadata artist="anything2text" -shortest h264_aac.mp4
ffmpeg $F $V -c:v libx264 -g 5 -pix_fmt yuv420p -movflags frag_keyframe+empty_moov frag.mp4
ffmpeg $F $V -c:v mjpeg -q:v 20 clip.mov
ffmpeg $F $V $A -c:v flv1 -c:a libmp3lame -ar 22050 -b:a 32k -shortest clip.flv
ffmpeg $F $V $A -c:v mpeg4 -q:v 20 -c:a pcm_u8 -ar 8000 -metadata title="A2T Avi" -shortest clip.avi
ffmpeg $F $V $A -c:v libvpx -b:v 50k -c:a libopus -b:a 16k -metadata title="A2T WebM" -shortest clip.webm
ffmpeg $F $A -c:a aac -b:a 24k -metadata title="A2T Audio" tone.m4a
