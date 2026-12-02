"""Generate local synthesized narration and mux it with actual browser capture."""
import argparse
import json
from pathlib import Path
import subprocess

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser()
parser.add_argument('--audio-only', action='store_true')
parser.add_argument('--run', default='run3')
parser.add_argument('--hold-scan-frame', type=float, default=None,
                    help='Optional actual frame timestamp to hold over seconds 180–190 for readability.')
args = parser.parse_args()
temporary = root / 'tmp/day7/audio'
temporary.mkdir(parents=True, exist_ok=True)
chapters = json.loads((root / 'demo/narration.json').read_text())
metadata = [';FFMETADATA1', 'title=PS-1 — Invoice Processing',
            'comment=Actual local workflow recording with synthesized narration. No live Claude calls.']
offset = 0
for index, chapter in enumerate(chapters):
    script = temporary / f'{index}.txt'
    source = temporary / f'{index}.aiff'
    audio = temporary / f'{index}.wav'
    script.write_text(chapter['text'])
    subprocess.run(['say', '-v', 'Daniel', '-r', '190', '-f', str(script), '-o', str(source)], check=True)
    duration = float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', str(source)], text=True))
    if duration > chapter['seconds']:
        raise RuntimeError(f'Chapter {index} narration exceeds its time budget: {duration}')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(source), '-af', 'apad',
        '-t', str(chapter['seconds']), '-ar', '48000', '-ac', '1', str(audio)], check=True)
    metadata.extend(['[CHAPTER]', 'TIMEBASE=1/1000', f'START={offset*1000}',
        f'END={(offset+chapter["seconds"])*1000}', f'title={chapter["title"]}'])
    offset += chapter['seconds']
    print(f'Chapter {index+1}: narration {duration:.1f}s / slot {chapter["seconds"]}s', flush=True)
concat = temporary / 'concat.txt'
concat.write_text(''.join(f"file '{i}.wav'\n" for i in range(len(chapters))))
narration = temporary / 'narration.wav'
subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'concat', '-safe', '0', '-i',
    str(concat), '-c', 'copy', str(narration)], check=True)
(temporary / 'chapters.txt').write_text('\n'.join(metadata)+'\n')
if not args.audio_only:
    output = root / 'demo/invoice-processing-demo.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(root / f'tmp/day7/{args.run}/browser.mp4'),
        '-i', str(narration), '-i', str(temporary / 'chapters.txt'), '-map', '0:v:0', '-map', '1:a:0',
        '-map_metadata', '2', '-map_chapters', '2', '-c:v', 'copy', '-c:a', 'aac', '-b:a', '128k',
        '-t', str(offset), '-movflags', '+faststart', str(output)], check=True)
    if args.hold_scan_frame is not None:
        original=temporary/'unheld-demo.mp4'
        output.replace(original)
        timestamp=args.hold_scan_frame
        filters=(f'[0:v]split=3[a][b][c];[a]trim=end=180,setpts=PTS-STARTPTS[first];'
                 f'[b]trim=start={timestamp}:end={timestamp+.5},setpts=PTS-STARTPTS,'
                 'tpad=stop_mode=clone:stop_duration=9.5[hold];'
                 '[c]trim=start=190,setpts=PTS-STARTPTS[last];'
                 '[first][hold][last]concat=n=3:v=1:a=0[v]')
        try:
            subprocess.run(['ffmpeg','-v','error','-y','-i',str(original),'-filter_complex',filters,
                '-map','[v]','-map','0:a:0','-map_metadata','0','-map_chapters','0',
                '-c:v','libx264','-preset','veryfast','-crf','20','-pix_fmt','yuv420p',
                '-c:a','copy','-movflags','+faststart',str(output)],check=True)
        except subprocess.CalledProcessError:
            original.replace(output)
            raise
    print(f'Wrote {output}')
