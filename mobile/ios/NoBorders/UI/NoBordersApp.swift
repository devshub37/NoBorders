import SwiftUI

@main
struct NoBordersApp: App {
    @StateObject private var manager = HybridConnectionManager()
    @Environment(\.scenePhase) private var scenePhase

    private static let isRunningTests = ProcessInfo.processInfo.environment["XCTestConfigurationFilePath"] != nil

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(manager)
                .task {
                    guard !Self.isRunningTests else { return }
                    await manager.requestAllPermissionsUpfrontIfNeeded()
                }
                .onChange(of: scenePhase) { phase in
                    guard !Self.isRunningTests else { return }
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
