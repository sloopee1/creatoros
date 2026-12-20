"""Makes an own-work 'gameplay capture' test file: a moving test pattern with a tone. Made by this script,
so CreatorOS holds every right to it. Usage: python make_capture.py out.mp4 [seconds]"""
import subprocess
import sys

out = sys.argv[1]
secs = float(sys.argv[2]) if len(sys.argv) > 2 else 12
subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={secs}",
                "-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={secs}",
                "-vf", "drawtext=text='OWN CAPTURE TEST %{pts\\:hms}':x=20:y=20:fontsize=24:fontcolor=white:box=1:boxcolor=black@0.5",
                "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out], check=True)
