import SwiftUI

struct VLensStatusPill: View {
    let text: String
    var tone: Color = .secondary
    var body: some View {
        Text(text)
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(tone.opacity(0.14), in: Capsule())
            .foregroundStyle(tone)
    }
}

struct VLensCard<Content: View>: View {
    let title: String
    var subtitle: String = ""
    @ViewBuilder var content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text(title).font(.headline)
            if !subtitle.isEmpty {
                Text(subtitle).font(.caption).foregroundStyle(.secondary)
            }
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay {
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(Color.primary.opacity(0.06))
        }
    }
}

struct VLensEmptyState: View {
    let title: String
    let detail: String
    let actionTitle: String
    let action: () -> Void
    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "tray")
                .font(.system(size: 28))
                .foregroundStyle(.secondary)
            Text(title).font(.title3.weight(.semibold))
            Text(detail)
                .font(.callout)
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 420)
            Button(actionTitle, action: action)
                .buttonStyle(.borderedProminent)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(32)
    }
}

struct VLensMetricCard: View {
    let title: String
    let value: String
    let footnote: String
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.caption).foregroundStyle(.secondary)
            Text(value).font(.system(size: 28, weight: .semibold, design: .rounded))
            Text(footnote).font(.caption2).foregroundStyle(.secondary)
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

struct VLensAuditTimeline: View {
    let rows: [[String: Any]]
    var body: some View {
        if rows.isEmpty {
            Text(L("尚无审计记录。")).foregroundStyle(.secondary).font(.callout)
        } else {
            VStack(alignment: .leading, spacing: 8) {
                ForEach(Array(rows.suffix(12).enumerated()), id: \.offset) { _, row in
                    HStack(alignment: .top, spacing: 8) {
                        Circle().fill(Color.accentColor).frame(width: 7, height: 7).padding(.top, 5)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(CongressJSON.string(row["kind"]).isEmpty ? CongressJSON.string(row["event"]) : CongressJSON.string(row["kind"]))
                                .font(.callout.weight(.medium))
                            Text(String(describing: row["detail"] ?? row))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                                .lineLimit(3)
                        }
                    }
                }
            }
        }
    }
}

struct VLensPhase5Split<Left: View, Right: View>: View {
    let left: Left
    let right: Right
    init(@ViewBuilder left: () -> Left, @ViewBuilder right: () -> Right) {
        self.left = left()
        self.right = right()
    }
    var body: some View {
        HStack(spacing: 0) {
            left
                .frame(minWidth: 280, idealWidth: 300, maxWidth: 340, maxHeight: .infinity, alignment: .topLeading)
            Divider()
            right
                .frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        }
    }
}

func vlensTone(for status: String) -> Color {
    switch status.uppercased() {
    case "BLOCKED", "NOT_STARTED", "FALSE", "NOT_IMPLEMENTED": return .orange
    case "PARTIAL", "CANDIDATE_LOCAL", "JOURNAL_LOCAL": return .blue
    case "AVAILABLE", "OK", "TRUE", "IMPLEMENTED", "ACTIVE", "ACCEPTED_LOCAL", "LOCAL_READY": return .green
    default: return .secondary
    }
}
