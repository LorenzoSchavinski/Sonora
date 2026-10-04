/// The account behind the bearer token.
class AuthUser {
  const AuthUser({required this.email});

  factory AuthUser.fromJson(Map<String, dynamic> json) =>
      AuthUser(email: json['email'] as String);

  final String email;
}
