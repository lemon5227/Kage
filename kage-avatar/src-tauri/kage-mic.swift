// The microphone without what this Mac itself plays (a video, music, Kage's own voice): 16 kHz mono int16 on stdout.
// Ends when the microphone changes; core/ears.py then starts it again. A closed pipe ends it too.
import AVFoundation

let asked = DispatchSemaphore(value: 0)
var allowed = false
AVCaptureDevice.requestAccess(for: .audio) { allowed = $0; asked.signal() }
asked.wait()
if !allowed { exit(1) }
let engine = AVAudioEngine(), node = engine.inputNode
try node.setVoiceProcessingEnabled(true)
node.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
node.isVoiceProcessingAGCEnabled = false
let gain: Float = 4                 // the system turns the microphone down by 12 dB in this mode
let from = node.outputFormat(forBus: 0)
let mono = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: from.sampleRate, channels: 1, interleaved: false)!
let to = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
let converter = AVAudioConverter(from: mono, to: to)!
node.installTap(onBus: 0, bufferSize: 4800, format: from) { heard, _ in
    let one = AVAudioPCMBuffer(pcmFormat: mono, frameCapacity: heard.frameLength)!
    one.frameLength = heard.frameLength
    for i in 0..<Int(heard.frameLength) { one.floatChannelData![0][i] = max(-1, min(1, heard.floatChannelData![0][i] * gain)) }
    let out = AVAudioPCMBuffer(pcmFormat: to, frameCapacity: 16000)!
    var given = false
    converter.convert(to: out, error: nil) { _, status in
        status.pointee = given ? .noDataNow : .haveData
        defer { given = true }
        return given ? nil : one
    }
    FileHandle.standardOutput.write(Data(bytes: out.int16ChannelData![0], count: Int(out.frameLength) * 2))
}
engine.prepare()
try engine.start()
NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { _ in exit(0) }
RunLoop.main.run()
