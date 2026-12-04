import Foundation
let source=URL(fileURLWithPath:CommandLine.arguments[1])
let output=URL(fileURLWithPath:CommandLine.arguments[2])
let values=try JSONDecoder().decode([String:String].self,from:Data(contentsOf:source))
var converted:[String:String]=[:]
for key in values.keys {converted[key]=key.applyingTransform(StringTransform(rawValue:"Hans-Hant"),reverse:false) ?? key}
try JSONEncoder().encode(converted).write(to:output)
