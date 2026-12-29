// Bundled OCR helper using macOS Vision (no Homebrew / external dylibs).
// Usage: wxidx-ocr <image-path> [langs e.g. chi_sim+eng]
// Prints recognized plain text, lines sorted top-to-bottom / left-to-right.
import Foundation
import Vision
import AppKit

func fail(_ msg: String, _ code: Int32 = 1) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(code)
}

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: wxidx-ocr <image> [langs]", 2) }
let path = args[1]
let langArg = args.count >= 3 ? args[2] : "chi_sim+eng"
guard let image = NSImage(contentsOfFile: path) else { fail("cannot open image: \(path)") }
var rect = CGRect(origin: .zero, size: image.size)
guard let cg = image.cgImage(forProposedRect: &rect, context: nil, hints: nil) else {
    fail("cannot decode image: \(path)")
}

let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true

var wanted: [String] = []
for raw in langArg.split(separator: "+") {
    let name = raw.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if name.isEmpty { continue }
    if name.hasPrefix("chi_sim") || name.hasPrefix("zh-cn") || name.hasPrefix("zh-hans") {
        wanted.append("zh-Hans")
    } else if name.hasPrefix("chi_tra") || name.hasPrefix("zh-tw") || name.hasPrefix("zh-hant") {
        wanted.append("zh-Hant")
    } else if name.hasPrefix("eng") || name.hasPrefix("en") {
        wanted.append("en-US")
    } else {
        wanted.append(String(raw))
    }
}
if wanted.isEmpty { wanted = ["zh-Hans", "en-US"] }
if let supported = try? request.supportedRecognitionLanguages() {
    let filtered = wanted.filter { supported.contains($0) }
    if !filtered.isEmpty { request.recognitionLanguages = filtered }
} else {
    request.recognitionLanguages = wanted
}

let handler = VNImageRequestHandler(cgImage: cg, options: [:])
do {
    try handler.perform([request])
} catch {
    fail("vision perform failed: \(error)")
}

let observations = request.results ?? []
let sorted = observations.sorted { a, b in
    let ay = a.boundingBox.origin.y, by = b.boundingBox.origin.y
    if abs(ay - by) > 0.012 { return ay > by }
    return a.boundingBox.origin.x < b.boundingBox.origin.x
}
var lines: [String] = []
for obs in sorted {
    if let cand = obs.topCandidates(1).first {
        let text = cand.string.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.isEmpty { lines.append(text) }
    }
}
if !lines.isEmpty {
    print(lines.joined(separator: "\n"))
}
