from django.db import migrations

def seed_data(apps, schema_editor):
    # Retrieve the historical version of the GlossaryTerm model
    GlossaryTerm = apps.get_model('helpdesk', 'GlossaryTerm')
    
    # Seed initial config/glossary data
    GlossaryTerm.objects.get_or_create(
        term="VOIP", 
        definition="Voice over Internet Protocol communication."
    )
    GlossaryTerm.objects.get_or_create(
        term="Escalation", 
        definition="Moving a support ticket to a higher tier engineer."
    )

def reverse_seed(apps, schema_editor):
    # Retrieve the historical model version during a rollback
    GlossaryTerm = apps.get_model('helpdesk', 'GlossaryTerm')
    
    # Safely remove the seeded data if the migration is unapplied
    GlossaryTerm.objects.filter(term__in=["VOIP", "Escalation"]).delete()

class Migration(migrations.Migration):

    dependencies = [
        # This properly links it to the last successful migration in the app chain
        ('helpdesk', '0007_add_database_backup'),
    ]

    operations = [
        migrations.RunPython(seed_data, reverse_code=reverse_seed),
    ]
