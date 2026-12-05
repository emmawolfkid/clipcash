"""Freeze reviewed creative revisions and enforce the lifecycle on both supported databases."""
from django.db import migrations
from apps.core.migration_ops import MariaDBRunSQL, PostgreSQLRunSQL, changed, check_error, privilege_error, trigger, drop_triggers

FIELDS = ("campaign_id", "name", "title", "description", "media_type", "image_key", "video_id", "placement",
          "starts_at", "ends_at", "destination_url", "cta_label", "display_seconds", "priority", "rotation_enabled",
          "frequency_limit", "skip_after_seconds", "midroll_after_seconds", "configured_by_id")
TRANSITIONS = {
    "DRAFT": ("SUBMITTED", "ENDED"), "SUBMITTED": ("APPROVED", "REJECTED", "DRAFT", "ENDED"),
    "REJECTED": ("DRAFT", "ENDED", "ARCHIVED"), "APPROVED": ("PUBLISHED", "DRAFT", "ENDED"),
    "PUBLISHED": ("PAUSED", "ENDED"), "PAUSED": ("PUBLISHED", "DRAFT", "ENDED"), "ENDED": ("ARCHIVED",),
}
allowed = " OR ".join("(OLD.status = '%s' AND NEW.status IN (%s))" %
    (source, ",".join("'%s'" % target for target in targets)) for source, targets in TRANSITIONS.items())
pg_changed = " OR ".join(f"NEW.{field} IS DISTINCT FROM OLD.{field}" for field in FIELDS)


class Migration(migrations.Migration):
    dependencies = [("advertising", "0006_alter_advertisement_approved_revision_and_more")]
    operations = [
        MariaDBRunSQL([
            trigger("advertisement_insert", "BEFORE INSERT", "advertising_advertisement", f"""
                IF NEW.status <> 'DRAFT' OR NEW.approved_revision IS NOT NULL THEN
                    {check_error('advertisements must start as unapproved drafts')}
                END IF;"""),
            trigger("advertisement_update", "BEFORE UPDATE", "advertising_advertisement", f"""
                IF {changed('campaign_id', 'created_by_id')} THEN
                    {privilege_error('advertisement ownership is immutable')}
                END IF;
                IF NEW.revision < OLD.revision OR (OLD.status NOT IN ('DRAFT','REJECTED') AND
                    {changed(*FIELDS)}) THEN
                    {check_error('reviewed advertisement configuration is immutable')}
                END IF;
                IF {changed('status')} AND NOT ({allowed}) THEN
                    {check_error('invalid advertisement transition')}
                END IF;
                IF NEW.status IN ('APPROVED','PUBLISHED','PAUSED') AND
                    (NEW.reviewed_by_id = NEW.created_by_id OR NEW.reviewed_by_id = NEW.configured_by_id) THEN
                    {check_error('independent advertisement review is required')}
                END IF;"""),
            trigger("advertisement_delete", "BEFORE DELETE", "advertising_advertisement",
                    privilege_error('archive advertisements instead of deleting')),
        ], drop_triggers("advertisement_delete", "advertisement_update", "advertisement_insert")),
        PostgreSQLRunSQL(f"""
            CREATE FUNCTION advertising_creative_guard() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'DELETE' THEN
                    RAISE EXCEPTION 'archive advertisements instead of deleting' USING ERRCODE='insufficient_privilege';
                ELSIF TG_OP = 'INSERT' THEN
                    IF NEW.status <> 'DRAFT' OR NEW.approved_revision IS NOT NULL THEN
                        RAISE EXCEPTION 'advertisements must start as unapproved drafts' USING ERRCODE='check_violation';
                    END IF;
                ELSE
                    IF NEW.campaign_id IS DISTINCT FROM OLD.campaign_id OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id THEN
                        RAISE EXCEPTION 'advertisement ownership is immutable' USING ERRCODE='insufficient_privilege';
                    END IF;
                    IF NEW.revision < OLD.revision OR (OLD.status NOT IN ('DRAFT','REJECTED') AND ({pg_changed})) THEN
                        RAISE EXCEPTION 'reviewed advertisement configuration is immutable' USING ERRCODE='check_violation';
                    END IF;
                    IF NEW.status <> OLD.status AND NOT ({allowed}) THEN
                        RAISE EXCEPTION 'invalid advertisement transition' USING ERRCODE='check_violation';
                    END IF;
                    IF NEW.status IN ('APPROVED','PUBLISHED','PAUSED') AND
                        (NEW.reviewed_by_id = NEW.created_by_id OR NEW.reviewed_by_id = NEW.configured_by_id) THEN
                        RAISE EXCEPTION 'independent advertisement review is required' USING ERRCODE='check_violation';
                    END IF;
                END IF;
                RETURN NEW;
            END; $$;
            CREATE TRIGGER advertising_creative_guard BEFORE INSERT OR UPDATE OR DELETE ON advertising_advertisement
                FOR EACH ROW EXECUTE FUNCTION advertising_creative_guard();
        """, "DROP TRIGGER advertising_creative_guard ON advertising_advertisement; DROP FUNCTION advertising_creative_guard();"),
    ]
