/// The public step a chat's running turn is on.
enum TurnStage { understanding, searching, writing }

/// One progress poll's stage; null when the chat has no turn running.
TurnStage? turnStageFromJson(Map<String, dynamic> json) {
  final stage = json['stage'];
  return stage is String ? TurnStage.values.asNameMap()[stage] : null;
}
