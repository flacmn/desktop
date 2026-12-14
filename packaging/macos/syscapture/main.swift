// flacmn-syscapture: the Mac's own sound (everything it plays: a video, a browser, flacmn itself), for Add music's
// "This Mac's sound" input (libmn/capture/inputs.py, SystemInput). ScreenCaptureKit, macOS 13 or later.
//
//   flacmn-syscapture [--rate 48000] [--channels 2]
//
// Writes the sound to stdout as 32-bit float, little-endian, interleaved frames, without a break: when nothing plays
// (ScreenCaptureKit may send nothing then) it writes silence for the time that passed, so the stream keeps the clock.
// Lines to stderr:
//   started         capture is running
//   gap <seconds>   audio went missing between two buffers (filled with silence, so the timing holds)
//   error <text>    it stopped; the exit code says why (3: the Screen Recording permission isn't given)
// Stops when stdout is closed or on SIGTERM / SIGINT.
// Build: packaging/macos/syscapture/build.sh (into packaging/bin, which goes into the app's bin/).

import CoreMedia
import Foundation
import ScreenCaptureKit

setvbuf(stderr, nil, _IONBF, 0)
signal(SIGPIPE, SIG_IGN)

func say(_ line: String) {
    FileHandle.standardError.write((line + "\n").data(using: .utf8)!)
}

func fail(_ text: String, _ code: Int32) -> Never {
    say("error " + text.replacingOccurrences(of: "\n", with: " "))
    exit(code)
}

func option(_ name: String, _ fallback: Int) -> Int {
    let args = CommandLine.arguments
    if let i = args.firstIndex(of: name), i + 1 < args.count, let v = Int(args[i + 1]) { return v }
    return fallback
}

let rate = option("--rate", 48000)
let channels = option("--channels", 2)
let queue = DispatchQueue(label: "flacmn.syscapture")

let idleAfter = 0.3       // no buffer for this long: nothing is playing, write silence up to...
let idleLag = 0.15        // ...this far behind now, so a buffer still on its way isn't written over

func hostNow() -> Double { CMTimeGetSeconds(CMClockGetTime(CMClockGetHostTimeClock())) }

func writeAll(_ bytes: UnsafeRawBufferPointer) {
    var at = 0
    while at < bytes.count {
        let n = write(1, bytes.baseAddress! + at, bytes.count - at)
        if n <= 0 { exit(0) }                 // flacmn closed the pipe: it's done
        at += n
    }
}

final class Sink: NSObject, SCStreamOutput, SCStreamDelegate {
    var next: Double? = nil        // the host time the next frame written belongs to
    var lastBuffer = 0.0           // when the last buffer arrived

    func silence(_ seconds: Double) {
        let frames = Int((seconds * Double(rate)).rounded())
        guard frames > 0 else { return }
        let zeros = [Float](repeating: 0, count: frames * channels)
        zeros.withUnsafeBytes { writeAll($0) }
        next! += Double(frames) / Double(rate)
    }

    // called every 0.1 s on the capture queue
    func tick() {
        guard let at = next else { return }
        let now = hostNow()
        if now - lastBuffer > idleAfter, now - idleLag > at { silence(now - idleLag - at) }
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, sb.isValid, CMSampleBufferGetNumSamples(sb) > 0 else { return }
        guard let fd = CMSampleBufferGetFormatDescription(sb),
              let asbd = CMAudioFormatDescriptionGetStreamBasicDescription(fd)?.pointee else { return }
        let before = lastBuffer
        lastBuffer = hostNow()
        let frames = CMSampleBufferGetNumSamples(sb)
        let start = CMTimeGetSeconds(CMSampleBufferGetPresentationTimeStamp(sb))
        var skip = 0                               // frames already covered by silence written while idle
        if let at = next {
            if start - at > 0.005 {
                if lastBuffer - before < idleAfter { say(String(format: "gap %.4f", start - at)) }  // not just idle
                silence(start - at)
            } else if at - start > 0.0005 {
                skip = min(frames, Int(((at - start) * asbd.mSampleRate).rounded()))
            }
        }
        next = start + Double(frames) / asbd.mSampleRate
        if skip >= frames { return }

        var size = 0
        CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: &size, bufferListOut: nil, bufferListSize: 0, blockBufferAllocator: nil,
            blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil)
        let raw = UnsafeMutableRawPointer.allocate(byteCount: size, alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        let abl = raw.bindMemory(to: AudioBufferList.self, capacity: 1)
        var block: CMBlockBuffer?
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: nil, bufferListOut: abl, bufferListSize: size,
            blockBufferAllocator: kCFAllocatorDefault, blockBufferMemoryAllocator: kCFAllocatorDefault,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment, blockBufferOut: &block)
        guard status == noErr else { return }
        let buffers = UnsafeMutableAudioBufferListPointer(abl)
        let isFloat = asbd.mFormatFlags & kAudioFormatFlagIsFloat != 0 && asbd.mBitsPerChannel == 32
        guard isFloat else { fail("the sound arrived as \(asbd.mBitsPerChannel)-bit integers", 1) }
        let planar = asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved != 0
        let have = Int(asbd.mChannelsPerFrame)

        // interleave into `channels` channels: a mono source goes to both, extra channels are left out
        let n = frames - skip
        var out = [Float](repeating: 0, count: n * channels)
        for c in 0..<channels {
            let src = min(c, have - 1)
            if planar {
                guard src < buffers.count, let p = buffers[src].mData?.assumingMemoryBound(to: Float.self) else { continue }
                for i in 0..<n { out[i * channels + c] = p[skip + i] }
            } else {
                guard let p = buffers[0].mData?.assumingMemoryBound(to: Float.self) else { continue }
                for i in 0..<n { out[i * channels + c] = p[(skip + i) * have + src] }
            }
        }
        out.withUnsafeBytes { writeAll($0) }
    }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fail(error.localizedDescription, 1)
    }
}

let sink = Sink()
var running: SCStream? = nil

func stopAndExit() {
    guard let s = running else { exit(0) }
    s.stopCapture { _ in exit(0) }
}

for sig in [SIGTERM, SIGINT] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { stopAndExit() }
    src.resume()
    _ = Unmanaged.passRetained(src)          // kept for the life of the process
}

Task {
    do {
        let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
        guard let display = content.displays.first else { fail("no display to capture the sound of", 1) }
        let filter = SCContentFilter(display: display, excludingApplications: [], exceptingWindows: [])
        let config = SCStreamConfiguration()
        config.capturesAudio = true
        config.sampleRate = rate
        config.channelCount = channels
        config.excludesCurrentProcessAudio = true      // this helper plays nothing; flacmn's own sound is kept
        config.width = 2                               // the picture isn't wanted: as small and slow as it goes
        config.height = 2
        config.minimumFrameInterval = CMTime(value: 1, timescale: 1)
        let stream = SCStream(filter: filter, configuration: config, delegate: sink)
        try stream.addStreamOutput(sink, type: .audio, sampleHandlerQueue: queue)
        try stream.addStreamOutput(sink, type: .screen, sampleHandlerQueue: queue)
        try await stream.startCapture()
        running = stream
        queue.async {
            sink.next = hostNow()
            sink.lastBuffer = sink.next!
            say("started")
        }
        let timer = DispatchSource.makeTimerSource(queue: queue)
        timer.schedule(deadline: .now() + 0.1, repeating: 0.1)
        timer.setEventHandler { sink.tick() }
        timer.resume()
        _ = Unmanaged.passRetained(timer)
    } catch {
        let code = (error as NSError).code
        // -3801: the user declined (Screen Recording is off for flacmn in System Settings)
        fail(error.localizedDescription, code == -3801 ? 3 : 1)
    }
}

// stdin closing (flacmn quit) stops the capture too
DispatchQueue.global().async {
    while FileHandle.standardInput.availableData.count > 0 {}
    DispatchQueue.main.async { stopAndExit() }
}

dispatchMain()
