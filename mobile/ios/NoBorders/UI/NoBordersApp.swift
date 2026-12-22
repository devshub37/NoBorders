import SwiftUI

@main
struct NoBordersApp: App {
    @StateObject private var manager = HybridConnectionManager()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(manager)
                .task {
                    await manager.requestAllPermissionsUpfrontIfNeeded()
                }
                .onChange(of: scenePhase) { phase in
                    if phase == .active {
                        Task {
                            await manager.syncClipboardIfChanged()
                            await manager.checkForAppUpdateIfStale()
                        }
                    }
                }
        }
    }
}
