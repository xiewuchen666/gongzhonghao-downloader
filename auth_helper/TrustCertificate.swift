import Foundation
import Security

// Trust only the certificate generated for this application's local connection.
guard CommandLine.arguments.count == 2 else { exit(2) }
do {
    let pem = try String(contentsOfFile: CommandLine.arguments[1], encoding: .utf8)
    let body = pem.replacingOccurrences(of: "-----BEGIN CERTIFICATE-----", with: "").replacingOccurrences(of: "-----END CERTIFICATE-----", with: "").components(separatedBy: .whitespacesAndNewlines).joined()
    guard let data = Data(base64Encoded: body), let cert = SecCertificateCreateWithData(nil, data as CFData) else { exit(3) }
    let added = SecItemAdd([kSecClass: kSecClassCertificate, kSecValueRef: cert] as CFDictionary, nil)
    guard added == errSecSuccess || added == errSecDuplicateItem else { exit(4) }
    let result = SecTrustSettingsSetTrustSettings(cert, .user, nil)
    exit(result == errSecSuccess ? 0 : 5)
} catch { exit(6) }
