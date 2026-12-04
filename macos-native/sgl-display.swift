// sgl-display - a virtual monitor "DJI Goggles" (1920x1080, 100 Hz by default) for Shramko Goggles Link (macOS).
//
// While this program runs, macOS has one more display; the sim is put on it and sgl-capture streams it into
// the goggles, so the Mac can fly with its lid closed. It prints "displayID <n>" on stdout once the display
// exists, and removes the display when it ends (SIGTERM, SIGINT, or its stdin closing = the app went away).
//
// Build:  see build.sh (needs -import-objc-header sgl-display.h)
// Usage:  sgl-display [--width 1920] [--height 1080] [--hz 100] [--name "DJI Goggles"]
//
// Part of Shramko Goggles Link (AGPL-3.0-or-later).

import CoreGraphics
import Foundation

var width = 1920, height = 1080
var hz = 100.0
var name = "DJI Goggles"
var it = CommandLine.arguments.dropFirst().makeIterator()
while let a = it.next() {
    switch a {
    case "--width": width = Int(it.next() ?? "") ?? width
    case "--height": height = Int(it.next() ?? "") ?? height
    case "--hz": hz = Double(it.next() ?? "") ?? hz
    case "--name": name = it.next() ?? name
    default: break
    }
}

func say(_ s: String) {
    FileHandle.standardOutput.write((s + "\n").data(using: .utf8)!)
}

let descriptor = CGVirtualDisplayDescriptor()
descriptor.queue = DispatchQueue.main
descriptor.name = name
descriptor.maxPixelsWide = UInt32(width)
descriptor.maxPixelsHigh = UInt32(height)
// a 27-inch-like size: macOS picks a normal (not tiny) text size for 1920x1080
descriptor.sizeInMillimeters = CGSize(width: 598, height: 336)
descriptor.vendorID = 0x2CA3          // DJI's USB vendor id, only as a label
descriptor.productID = 0x5347         // 'SG'
descriptor.serialNum = 1
descriptor.terminationHandler = { _, _ in
    FileHandle.standardError.write("the virtual display was removed by macOS\n".data(using: .utf8)!)
    exit(2)
}

guard let display = CGVirtualDisplay(descriptor: descriptor) else {
    FileHandle.standardError.write("macOS did not create the virtual display\n".data(using: .utf8)!)
    exit(1)
}
let settings = CGVirtualDisplaySettings()
settings.hiDPI = 0
settings.modes = [CGVirtualDisplayMode(width: UInt(width), height: UInt(height), refreshRate: CGFloat(hz))]
if !display.apply(settings) {
    FileHandle.standardError.write("could not set \(width)x\(height) at \(hz) Hz on the virtual display\n".data(using: .utf8)!)
    exit(1)
}
say("displayID \(display.displayID)")

// keep the display for as long as we live; end cleanly on a signal or when the parent closes our stdin
var keep: [Any] = [display, settings, descriptor]
for sig in [SIGTERM, SIGINT, SIGHUP] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { exit(0) }
    src.resume()
    keep.append(src)
}
DispatchQueue.global().async {
    _ = FileHandle.standardInput.readDataToEndOfFile()     // returns when the parent closes the pipe or dies
    DispatchQueue.main.async { exit(0) }
}
dispatchMain()
