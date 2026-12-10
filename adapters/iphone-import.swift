// macOS USB capture bridge. Build with: swiftc adapters/iphone-import.swift -o iphone-import
import Foundation
import ImageCaptureCore
import CryptoKit
import Darwin

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}
struct Item: Codable {
    let name: String
    let bytes: Int64
    let created: String
    let sha256: String?
}
func fingerprint(_ file: URL) throws -> String {
    let handle = try FileHandle(forReadingFrom: file)
    defer { try? handle.close() }
    var hash = SHA256()
    while let part = try handle.read(upToCount: 4 * 1024 * 1024), !part.isEmpty { hash.update(data: part) }
    return hash.finalize().map { String(format: "%02x", $0) }.joined()
}
final class Capture: NSObject, ICDeviceBrowserDelegate, ICCameraDeviceDelegate {
    let browser = ICDeviceBrowser()
    let args = Array(CommandLine.arguments.dropFirst())
    var chosen: ICCameraDevice?
    var ready = false
    var pending: [ICCameraFile] = []
    var inventory: [Item] = []
    let day = DateFormatter()
    var dest: URL { URL(fileURLWithPath: args[4], isDirectory: true) }
    func start() {
        guard args == ["list"] || (args.count == 5 && ["inventory", "copy"].contains(args[0])) else {
            fail("Use: iphone-import list | inventory|copy 'Device name' YYYY-MM-DD Area/City empty-or-matching-folder")
        }
        if args[0] != "list" {
            guard let zone = TimeZone(identifier: args[3]) else { fail("Use an IANA time zone") }
            day.calendar = Calendar(identifier:.gregorian)
            day.locale = Locale(identifier:"en_US_POSIX"); day.timeZone = zone; day.dateFormat = "yyyy-MM-dd"
            guard let date=day.date(from:args[2]), day.string(from:date)==args[2] else { fail("Invalid date") }
        }
        browser.delegate=self
        browser.browsedDeviceTypeMask=ICDeviceTypeMask(rawValue:ICDeviceTypeMask.camera.rawValue|ICDeviceLocationTypeMask.local.rawValue)!
        browser.start()
        DispatchQueue.main.asyncAfter(deadline:.now() + (args[0] == "list" ? 5 : 100)) {
            if self.args[0] == "list" { print("Device list complete."); exit(0) }
            if !self.ready { fail("No ready matching camera catalog. Unlock the phone, allow the accessory and check the device name.") }
        }
    }
    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) {
        guard let camera=device as? ICCameraDevice, let name=camera.name else { return }
        if args[0]=="list" { print(name); return }
        guard name == args[1] else{return}
        if chosen != nil { fail("Duplicate device name. Disconnect the other device.") }
        chosen=camera;camera.delegate=self;camera.requestOpenSession()
    }
    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) {
        if device === chosen { fail("Filming device disconnected. Completed files are retained.") }
    }
    func didRemove(_ device: ICDevice) { if device === chosen { fail("Device disconnected") } }
    func device(_ device: ICDevice, didOpenSessionWithError error: Error?) {
        if error != nil { fail("Device session unavailable. Unlock and trust the recording device.") }
    }
    func device(_ device: ICDevice, didCloseSessionWithError error: Error?) {}
    func cameraDevice(_ camera:ICCameraDevice,didAdd items:[ICCameraItem]) {}
    func cameraDevice(_ camera:ICCameraDevice,didRemove items:[ICCameraItem]) {}
    func cameraDevice(_ camera:ICCameraDevice,didReceiveThumbnail thumbnail:CGImage?,for item:ICCameraItem,error:Error?) {}
    func cameraDevice(_ camera:ICCameraDevice,didReceiveMetadata metadata:[AnyHashable:Any]?,for item:ICCameraItem,error:Error?) {}
    func cameraDevice(_ camera:ICCameraDevice,didRenameItems items:[ICCameraItem]) {}
    func cameraDeviceDidChangeCapability(_ camera:ICCameraDevice) {}
    func cameraDevice(_ camera:ICCameraDevice,didReceivePTPEvent eventData:Data) {}
    func cameraDeviceDidRemoveAccessRestriction(_ device:ICDevice) {}
    func cameraDeviceDidEnableAccessRestriction(_ device:ICDevice) {}
    func captureDate(_ file:ICCameraFile)->Date? { file.creationDate ?? file.fileCreationDate ?? file.modificationDate }
    func saveInventory(_ rows:[Item],_ filename:String) throws {
        let encoder=JSONEncoder();encoder.outputFormatting=[.prettyPrinted,.sortedKeys]
        try encoder.encode(rows).write(to:dest.appendingPathComponent(filename),options:.atomic)
    }
    func deviceDidBecomeReady(withCompleteContentCatalog device:ICCameraDevice) {
        guard device === chosen, !ready else{return}; ready=true
        pending=(device.mediaFiles ?? []).compactMap { $0 as? ICCameraFile }.filter {
            guard let dt=captureDate($0) else{return false};return day.string(from:dt)==args[2]
        }.sorted { ($0.name ?? "") < ($1.name ?? "") }
        let names=pending.compactMap(\.name)
        guard !pending.isEmpty,names.count==pending.count,Set(names.map{$0.lowercased()}).count==pending.count,
              names.allSatisfy({ !$0.isEmpty && !$0.hasPrefix(".") && !$0.contains("/") && !$0.contains("\\") }) else {
            fail("Empty catalog or ambiguous filenames. Inventory and resolve on the device before copying.")
        }
        do {
            try FileManager.default.createDirectory(at:dest,withIntermediateDirectories:true)
            let receipts=Set(["phone-inventory.json","phone-checksums.json"])
            let allowed=Set(names).union(receipts)
            let existing=try FileManager.default.contentsOfDirectory(atPath:dest.path)
            guard existing.allSatisfy({ allowed.contains($0) || $0.hasPrefix(".capture-") || $0==".DS_Store" || $0.hasPrefix("._") }) else { fail("Use a separate destination folder for this shoot and this phone.") }
            let rows=pending.map{ Item(name:$0.name!,bytes:Int64($0.fileSize),created:ISO8601DateFormatter().string(from:captureDate($0)!),sha256:nil) }
            try saveInventory(rows,"phone-inventory.json")
            print("Inventoried \(rows.count) items for \(args[2]).")
            if args[0]=="inventory" { exit(0) }
            copyNext(0)
        } catch { fail("Could not prepare or write the destination: \(error.localizedDescription)") }
    }
    func copyNext(_ index:Int) {
        guard index<pending.count else {
            do {try saveInventory(inventory,"phone-checksums.json"); print("Verified \(inventory.count) source files.");exit(0)}
            catch {fail("Cannot write the final receipt")}
        }
        let file=pending[index], name=file.name!, size=Int64(file.fileSize)
        let out=dest.appendingPathComponent(name)
        let temp=dest.appendingPathComponent(".capture-"+UUID().uuidString)
        do {
            guard FileManager.default.createFile(atPath:temp.path,contents:nil) else {fail("Cannot create temporary file")}
            let handle=try FileHandle(forWritingTo:temp);var hash=SHA256()
            func step(_ offset:Int64) {
                if offset==size {
                    do {
                        try handle.synchronize();try handle.close()
                        let sum=hash.finalize().map{String(format:"%02x",$0)}.joined()
                        guard try fingerprint(temp)==sum else{fail("Disk checksum mismatch for \(name)")}
                        if FileManager.default.fileExists(atPath:out.path) {
                            guard try fingerprint(out)==sum else{fail("Existing file differs: \(name). Retaining both files.")}
                            try FileManager.default.removeItem(at:temp)
                        } else {try FileManager.default.moveItem(at:temp,to:out)}
                        inventory.append(Item(name:name,bytes:size,created:ISO8601DateFormatter().string(from:captureDate(file)!),sha256:sum))
                        print("Verified \(index+1)/\(pending.count): \(name)")
                        DispatchQueue.main.async { self.copyNext(index+1) }
                    } catch {fail("Failed to verify \(name): \(error.localizedDescription)")}
                    return
                }
                file.requestReadData(atOffset:offset,length:min(4*1024*1024,size-offset)) { data,error in
                    guard error==nil,let data=data,!data.isEmpty,Int64(data.count)<=size-offset else{fail("USB read failed in \(name); complete files are retained")}
                    do {try handle.write(contentsOf:data);hash.update(data:data);DispatchQueue.main.async{step(offset+Int64(data.count))}}
                    catch {fail("Destination write failed")}
                }
            }
            step(0)
        } catch {fail("Cannot open temporary capture file")}
    }
}
setbuf(stdout,nil);let capture=Capture();capture.start();RunLoop.main.run()
