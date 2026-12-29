import AppKit
import SwiftUI

struct SettingsView: View {
    @EnvironmentObject private var app: AppState

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            HStack(spacing: 12) {
                if let img = BrandAssets.nsImage("logo-primary-128") {
                    Image(nsImage: img)
                        .resizable()
                        .interpolation(.high)
                        .frame(width: 44, height: 44)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("Treemoir 设置")
                        .font(.system(size: 18, weight: .semibold))
                        .foregroundStyle(Palette.ink)
                    Text("Every chat leaves a ring. · 你的本地微信记忆库")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                }
                Spacer()
                TagBadge(text: "3.0.0 (1)", style: .neutral)
            }

            Card(padding: 14) {
                VStack(alignment: .leading, spacing: 12) {
                    Text("外观")
                        .font(TypeScale.section)
                        .foregroundStyle(Palette.ink)
                    HStack(spacing: 8) {
                        ForEach(AppearanceMode.allCases) { mode in
                            Button {
                                app.setAppearance(mode)
                            } label: {
                                HStack(spacing: 6) {
                                    Image(systemName: icon(for: mode))
                                        .font(.system(size: 12, weight: .medium))
                                    Text(mode.label).font(TypeScale.smallMedium)
                                }
                                .foregroundStyle(app.appearance == mode ? Palette.accentInk : Palette.ink2)
                                .padding(.horizontal, 12)
                                .frame(height: 34)
                                .frame(maxWidth: .infinity)
                                .background(
                                    RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous)
                                        .fill(app.appearance == mode ? Palette.accentSoft : Palette.surface2)
                                )
                                .overlay(
                                    RoundedRectangle(cornerRadius: Metrics.radiusSm, style: .continuous)
                                        .stroke(app.appearance == mode ? Palette.accentLine : Palette.border, lineWidth: 1)
                                )
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("外观：\(mode.label)")
                            .accessibilityAddTraits(app.appearance == mode ? .isSelected : [])
                        }
                    }
                    Text("浅色为暖纸，深色为暖夜；默认跟随 macOS 系统外观。")
                        .font(TypeScale.xs)
                        .foregroundStyle(Palette.ink3)
                }
            }

            Card(padding: 14) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("本地记忆库")
                        .font(TypeScale.section)
                        .foregroundStyle(Palette.ink)
                    settingsRow(label: "连接状态", value: app.connection.label)
                    settingsRow(label: "数据目录", value: app.api.homePathDisplay)
                    settingsRow(label: "服务信息", value: app.api.runtimePathDisplay)
                    if let compat = app.api.homeCompatLabel {
                        Text(compat).font(TypeScale.xs).foregroundStyle(Palette.warning)
                    }
                    if let b = app.bootstrap {
                        settingsRow(label: "聊天记录", value: "\(Fmt.number(b.messagesTotal ?? 0)) 条 · \(Fmt.number(b.chatCount ?? 0)) 个会话")
                    }
                }
            }

            Card(padding: 14) {
                VStack(alignment: .leading, spacing: 10) {
                    Text("完整状态与设置")
                        .font(TypeScale.section)
                        .foregroundStyle(Palette.ink)
                    Text("健康汇总、媒体进度、错误与诊断、隐私与最近记录、推送摘要、MCP 配置和关于页都在主窗口的“状态与设置”里。")
                        .font(TypeScale.small)
                        .foregroundStyle(Palette.ink2)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(spacing: 8) {
                        Button("打开状态与设置") {
                            app.section = .settings
                            app.openMainWindow()
                        }
                        .buttonStyle(PrimaryButtonStyle(size: .small))
                        Button("重新打开欢迎向导") { app.openWelcome(step: nil) }
                            .buttonStyle(GhostButtonStyle(size: .small))
                        Button("关于 Treemoir") { app.showAbout() }
                            .buttonStyle(GhostButtonStyle(size: .small))
                    }
                }
            }

            HStack {
                Spacer()
                Text("Treemoir 3.0.0 (build 1) · 只读本地微信记忆库")
                    .font(TypeScale.xs)
                    .foregroundStyle(Palette.ink3)
            }
        }
        .padding(24)
        .frame(minWidth: 560, maxWidth: .infinity, minHeight: 500, maxHeight: .infinity, alignment: .topLeading)
        .background(Palette.bg)
        .background(
            WindowAccessor { window in
                if window.title != "Treemoir 设置" {
                    window.title = "Treemoir 设置"
                }
            }
        )
    }

    private func icon(for mode: AppearanceMode) -> String {
        switch mode {
        case .system: return "circle.lefthalf.filled"
        case .light: return "sun.max"
        case .dark: return "moon"
        }
    }

    private func settingsRow(label: String, value: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(label)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink3)
                .frame(width: 74, alignment: .leading)
            Text(value)
                .font(TypeScale.small)
                .foregroundStyle(Palette.ink2)
                .lineLimit(2)
                .truncationMode(.middle)
                .textSelection(.enabled)
            Spacer(minLength: 0)
        }
    }
}
