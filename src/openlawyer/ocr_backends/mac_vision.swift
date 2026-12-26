// mac_vision.swift — 内置 macOS 原生 PDFKit + Vision OCR 后端
//
// 用法：
//   mac_vision.swift --input <in.pdf> --output <out.json> [--dpi 200]
//                    [--pages 1-3,5] [--text-only] [--password ***]
//
// 输出：
//   {"backend":"mac_vision_swift","input":"...","page_count":2,"languages":[...],
//    "text_only":false,"pages":[{"pdf_page":1,"text":"...","width":595,"height":842,
//    "boxes":[{"text":"...","confidence":0.97,"bbox":[x,y,w,h]}]}]}
//
// bbox 为左上角原点的归一化坐标 [x, y, w, h]。所有识别在本机完成，不联网。

import Foundation
import PDFKit
import Vision
import CoreGraphics

struct OcrBox: Codable {
    let text: String
    let confidence: Float
    let bbox: [Double]
}

struct OcrPageOut: Codable {
    let pdf_page: Int
    let text: String
    let boxes: [OcrBox]
    let width: Double
    let height: Double
    var recognition_failed: Bool = false
}

struct OcrResult: Codable {
    let backend: String
    let input: String
    let page_count: Int
    let languages: [String]
    let text_only: Bool
    let pages: [OcrPageOut]
}

func argumentValue(_ name: String) -> String? {
    let args = CommandLine.arguments
    guard let index = args.firstIndex(of: name), index + 1 < args.count else { return nil }
    return args[index + 1]
}

func hasFlag(_ name: String) -> Bool {
    return CommandLine.arguments.contains(name)
}

let inputPath = argumentValue("--input")
let outputPath = argumentValue("--output") ?? "-"
let textOnly = hasFlag("--text-only")
let dpi = Double(argumentValue("--dpi") ?? "200") ?? 200.0
let password = argumentValue("--password") ?? ""
let requestedLanguages = ["zh-Hans", "zh-Hant", "yue-Hans", "en-US"]

guard let inputPath else {
    FileHandle.standardError.write("missing --input\n".data(using: .utf8)!)
    exit(2)
}
guard let document = PDFDocument(url: URL(fileURLWithPath: inputPath)) else {
    FileHandle.standardError.write("cannot open PDF: \(inputPath)\n".data(using: .utf8)!)
    exit(1)
}
if document.isLocked {
    if !password.isEmpty {
        document.unlock(withPassword: password)
    }
    if document.isLocked {
        FileHandle.standardError.write("PDF is encrypted; pass --password\n".data(using: .utf8)!)
        exit(1)
    }
}

func parsePages(_ spec: String?, pageCount: Int) -> [Int] {
    guard let spec, !spec.trimmingCharacters(in: .whitespaces).isEmpty else {
        return Array(1...max(0, pageCount))
    }
    var result: [Int] = []
    for part in spec.split(separator: ",") {
        let token = part.trimmingCharacters(in: .whitespaces)
        let pieces = token.split(separator: "-", maxSplits: 1)
        if pieces.count == 2, let start = Int(pieces[0]), let end = Int(pieces[1]) {
            if start <= end {
                for page in start...end where page >= 1 && page <= pageCount {
                    result.append(page)
                }
            }
        } else if let page = Int(token), page >= 1 && page <= pageCount {
            result.append(page)
        }
    }
    return Array(Set(result)).sorted()
}

func renderPage(_ page: PDFPage, dpi: Double) -> (CGImage, Double, Double)? {
    let box = page.bounds(for: .mediaBox)
    let scale = CGFloat(dpi / 72.0)
    let width = max(1, Int((box.width * scale).rounded()))
    let height = max(1, Int((box.height * scale).rounded()))
    guard let context = CGContext(
        data: nil,
        width: width,
        height: height,
        bitsPerComponent: 8,
        bytesPerRow: 0,
        space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else { return nil }
    context.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    context.fill(CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
    context.interpolationQuality = .high
    context.scaleBy(x: scale, y: scale)
    context.translateBy(x: -box.origin.x, y: -box.origin.y)
    page.draw(with: .mediaBox, to: context)
    guard let image = context.makeImage() else { return nil }
    return (image, Double(box.width), Double(box.height))
}

func recognize(_ image: CGImage, languages: [String]) -> ([OcrBox], String, Bool) {
    var ranSuccessfully = false
    func run(_ langs: [String]) -> [VNRecognizedTextObservation] {
        let request = VNRecognizeTextRequest()
        request.recognitionLevel = .accurate
        request.usesLanguageCorrection = true
        request.recognitionLanguages = langs
        let handler = VNImageRequestHandler(cgImage: image, options: [:])
        do {
            try handler.perform([request])
            ranSuccessfully = true
            return request.results ?? []
        } catch {
            return []
        }
    }
    var observations = run(languages)
    if observations.isEmpty && languages != ["zh-Hans", "zh-Hant", "en-US"] {
        // 某些 macOS 版本不接受 yue-Hans；退回 Apple 当前支持的三种语言。
        observations = run(["zh-Hans", "zh-Hant", "en-US"])
    }
    var boxes: [OcrBox] = []
    for observation in observations {
        guard let candidate = observation.topCandidates(1).first else { continue }
        let bb = observation.boundingBox
        let x = Double(bb.origin.x)
        let yTop = Double(1.0 - bb.origin.y - bb.height)
        let width = Double(bb.width)
        let height = Double(bb.height)
        boxes.append(OcrBox(
            text: candidate.string,
            confidence: candidate.confidence,
            bbox: [x, yTop, width, height]
        ))
    }
    boxes.sort { left, right in
        if abs(left.bbox[1] - right.bbox[1]) > 0.008 {
            return left.bbox[1] < right.bbox[1]
        }
        return left.bbox[0] < right.bbox[0]
    }
    return (boxes, boxes.map { $0.text }.joined(separator: "\n"), !ranSuccessfully)
}

let selected = parsePages(argumentValue("--pages"), pageCount: document.pageCount)
var pages: [OcrPageOut] = []
for pageNo in selected {
    guard let page = document.page(at: pageNo - 1) else { continue }
    let box = page.bounds(for: .mediaBox)
    if textOnly {
        let text = page.string ?? ""
        pages.append(OcrPageOut(
            pdf_page: pageNo,
            text: text,
            boxes: [],
            width: Double(box.width),
            height: Double(box.height)
        ))
        continue
    }
    guard let (image, width, height) = renderPage(page, dpi: dpi) else { continue }
    let (boxes, text, failed) = recognize(image, languages: requestedLanguages)
    pages.append(OcrPageOut(
        pdf_page: pageNo,
        text: text,
        boxes: boxes,
        width: width,
        height: height,
        recognition_failed: failed
    ))
}

let result = OcrResult(
    backend: "mac_vision_swift",
    input: inputPath,
    page_count: pages.count,
    languages: requestedLanguages,
    text_only: textOnly,
    pages: pages
)
let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
do {
    let data = try encoder.encode(result)
    if outputPath == "-" {
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write("\n".data(using: .utf8)!)
    } else {
        try data.write(to: URL(fileURLWithPath: outputPath), options: .atomic)
    }
} catch {
    FileHandle.standardError.write("cannot write JSON: \(error)\n".data(using: .utf8)!)
    exit(1)
}
