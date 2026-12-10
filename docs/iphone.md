# iPhone footage and remote control

The phone can provide the footage and start a workstation job. Large video, FFmpeg and speech processing stay on the runner. A mobile chat without a shell can read the returned JSON and guide.

## Capture unmodified originals

On a Mac with Xcode command-line tools and the iPhone connected by a data cable:

```sh
swiftc adapters/iphone-import.swift -o /tmp/ve-iphone-import
/tmp/ve-iphone-import list
/tmp/ve-iphone-import inventory "Filming iPhone" 2026-01-15 America/New_York /Volumes/Archive/shoot-inbox
/tmp/ve-iphone-import copy "Filming iPhone" 2026-01-15 America/New_York /Volumes/Archive/shoot-inbox
```

Replace the device name, date, time zone and folder. Unlock the filming phone and allow the accessory if iOS asks. The bridge uses Apple's Image Capture framework. It inventories the date, streams each file, compares the SHA-256 of the USB bytes with the disk readback and writes a receipt. The destination holds one shoot and one phone. Duplicate names or mismatched existing files stop the import. Re-running rechecks already-present files against the source. A disconnected run retains completed originals and any hidden partial data. It never erases the phone.

Alternatively use macOS Image Capture, the Windows Photos importer, or select unmodified originals in Photos and export them to an accessible drive. Confirm the selected date, counts and original format. A phone with optimized iCloud storage may need to download its full-resolution originals before a cable import succeeds.

## Start work from Shortcuts

1. On your workstation, install the kit and dependencies. Set up SSH with your existing method and a trusted key on a private network. Use your own restricted account; the kit installs no network listener.
2. Keep a private `phone-job.json` on that workstation. Point it to real folders accessible to that account. Example:
   ```json
   {"job":"/Volumes/Archive/shoot-job","sources":{"Phone":"/Volumes/Archive/shoot-inbox","Camera":"/Volumes/Card/CLIPS"},"workers":2}
   ```
3. On iPhone, add **Run Script over SSH** in Shortcuts. Fill the host, username and SSH key in Shortcuts. Use the fixed command below, replacing the paths. Do not interpolate arbitrary chat text into a shell command.
   ```sh
   /path/to/media-manager/.venv/bin/python /path/to/media-manager/examples/phone_job.py /path/to/phone-job.json prepare
   ```
4. Create a second shortcut with `status` in place of `prepare`. Add **Show Result** to see counts on the phone. Share that JSON with the assistant as needed. For a long shoot, keep the workstation awake and run the full CLI workflow in your normal persistent terminal session.

The host-side phone adapter and USB adapter are covered in the [verification record](verification.md). A phone can also open the finished team folder and editor guide without Shortcuts.
