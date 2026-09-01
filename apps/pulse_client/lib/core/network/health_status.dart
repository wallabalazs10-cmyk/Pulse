/// Immutable view of the Pulse API health response.
class HealthStatus {
  const HealthStatus({
    required this.status,
    required this.service,
    required this.version,
    required this.environment,
  });

  factory HealthStatus.fromJson(Map<String, dynamic> json) {
    return HealthStatus(
      status: json['status'] as String,
      service: json['service'] as String,
      version: json['version'] as String,
      environment: json['environment'] as String,
    );
  }

  final String status;
  final String service;
  final String version;
  final String environment;

  bool get isHealthy => status == 'ok';
}
