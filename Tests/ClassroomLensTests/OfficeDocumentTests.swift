import XCTest
import ScreenLensPortable

final class OfficeDocumentTests:XCTestCase {
    func testWordRoundTripKeepsChineseWhitespaceAndEscaping()throws{let text="课堂笔记：心脏 < > &\n第二行  两个空格\n\n末行";let data=try OfficeDocumentCodec.word(text);XCTAssertEqual(try OfficeDocumentCodec.read(data,kind:"docx"),text)}
    func testSpreadsheetRoundTripKeepsCellsAndUnicode()throws{let text="知识点\t答案\t备注\n窦房结\t正常起搏点\tα & β\nA\t\tC";XCTAssertEqual(try OfficeDocumentCodec.read(OfficeDocumentCodec.spreadsheet(text),kind:"xlsx"),text)}
    func testDeflatedDocumentFromIndependentZipWriter()throws{let data=try XCTUnwrap(Data(base64Encoded:"UEsDBBQAAAAIACqObl08P1FSlAAAALEAAAARAAAAd29yZC9kb2N1bWVudC54bWyzKbdKyU8uzU3NK1GoyM3JK7Yqt1XKKCkpsNLXL07OSM1NLNbLL0jNA8ql5RflJpYAuUXp+uX5RSkFRfnJqcXFmXnpuTn6RgYGZvq5iZl5SnY25VZJ+SmVILoARBSBiBK7591rnq/ujvIMeNrX/XzPyqczVyioJeYWWCs8W7Dw5aoeG32QIhBZBCYLwCTEIH2EI+0AUEsBAhQDFAAAAAgAKo5uXTw/UVKUAAAAsQAAABEAAAAAAAAAAAAAAIABAAAAAHdvcmQvZG9jdW1lbnQueG1sUEsFBgAAAAABAAEAPwAAAMMAAAAAAA=="));XCTAssertEqual(try OfficeDocumentCodec.read(data,kind:"docx"),"独立ZIP压缩器 & 校验")}
    func testCorruptOfficeIsRejected()throws{var data=try OfficeDocumentCodec.word("文字");let range=try XCTUnwrap(data.range(of:Data("文字".utf8)));data[range.lowerBound] ^= 1;XCTAssertThrowsError(try OfficeDocumentCodec.read(data,kind:"docx"));XCTAssertThrowsError(try OfficeDocumentCodec.read(Data(repeating:0,count:100),kind:"xlsx"));XCTAssertThrowsError(try OfficeDocumentCodec.word("bad\u{1}value"))}
}
