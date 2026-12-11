import SwiftUI
import UniformTypeIdentifiers

@main
struct NoBordersApp: App {
    @StateObject private var manager = HybridConnectionManager()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(manager)
        }
    }
}
