// Print the text of a PDF using macOS PDFKit (fallback when pdftotext/pypdf are missing).
// Usage: swift pdftext.swift file.pdf
import Foundation
import PDFKit

guard CommandLine.arguments.count > 1,
      let doc = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])) else { exit(1) }
for i in 0..<doc.pageCount {
    if let s = doc.page(at: i)?.string { print(s); print("") }
}
