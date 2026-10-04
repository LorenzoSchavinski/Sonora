import 'package:shared_preferences/shared_preferences.dart';

/// The job still running (or last known to be), so a restart picks it back up.
const generationJobKey = 'generation_job_id';

/// Dropped on sign out so the next account never resumes a stranger's job.
Future<void> clearStoredGenerationJob(SharedPreferences prefs) =>
    prefs.remove(generationJobKey);
