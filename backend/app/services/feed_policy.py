"""Opt-in controls for ordinary runs. Leave the inherited native sampler intact."""
import math
import re
from copy import deepcopy

from .native_controls import parse_execution_controls


def prepared_policy(options, population):
    if 'execution_controls' not in options:
        return None
    value = options['execution_controls']
    if ('paired_checkpoint_round' in options or 'reddit_checkpoint' in options
            or type(value) is not dict or set(value) - {'positive_quota_floor'} != {
                'schema_version', 'ranked', 'recommendation_presets', 'initial_follows', 'agent_activity'}
            or type(value['ranked']) is not bool or type(value['agent_activity']) is not list):
        raise ValueError('invalid feed policy')
    native = deepcopy(value)
    del native['ranked']
    # Percentages are integers on the wire to keep Python and browser identities identical.
    for item in native['agent_activity']:
        if type(item) is not dict or 'activity_probability' in item:
            raise ValueError('invalid activity')
        if 'probability_percent' in item:
            percent = item.pop('probability_percent')
            if type(percent) is not int or not 0 <= percent <= 100:
                raise ValueError('invalid percentage')
            item['activity_probability'] = percent / 100
    parse_execution_controls({'execution_controls': native}, options['platforms'], range(population))
    return native


def freeze(options, config):
    native = prepared_policy(options, len(config['agent_configs']))
    if native is not None:
        config['execution_controls'] = native
        if options['execution_controls']['ranked']:
            config['feed_policy_version'] = 1


def validate(options, config):
    native = prepared_policy(options, len(config['agent_configs']))
    saved = config.get('execution_controls')
    if (native is not None and saved != native
            or isinstance(saved, dict) and 'positive_quota_floor' in saved
            and (native is None or saved['positive_quota_floor'] is not True)):
        raise ValueError('changed native controls')
    ranked = native is not None and options['execution_controls']['ranked']
    if ('feed_policy_version' in config) != ranked or ranked and (
            type(config['feed_policy_version']) is not int or config['feed_policy_version'] != 1):
        raise ValueError('changed feed policy')


def _tokens(value):
    return set(re.findall(r'[\w]+', value.casefold()))


def ranker(platform, config, lane, agents):
    """Order only returned candidates, using stable native creation order for recency.

    This is an explainable local ordering policy. Relevance is lexical overlap
    with the project's topics. Network affinity is a directed follow.
    """
    weights = config[lane + '_config']
    recency, popularity, relevance, affinity = (
        weights[k] for k in ('recency_weight', 'popularity_weight', 'relevance_weight',
                             'echo_chamber_strength'))
    viral = weights['viral_threshold']
    if (type(viral) is not int or not 1 <= viral <= 1000000 or
            any(type(x) not in (float, int) or not math.isfinite(x) or not 0 <= x <= 1
                for x in (recency, popularity, relevance, affinity))):
        raise ValueError('invalid ranking settings')
    topics = config.get('event_config', {}).get('hot_topics', [])
    topic_words = _tokens(' '.join(t for t in topics if isinstance(t, str)))

    def rank(rows, evidence, actor):
        follows = {p[0] for p in platform.db.execute(
            'SELECT followee_id FROM follow WHERE follower_id=?', (actor,))}
        words = topic_words | _tokens(str(agents[actor].get('interested_topics', '')))
        order = {pid: i + 1 for i, pid in enumerate(sorted(r[0] for r in rows))}
        scores = {}
        for post, author, _, content, quote, _, likes, dislikes, shares in rows:
            terms = _tokens((content or '') + ' ' + (quote or ''))
            activity = (likes or 0) + (dislikes or 0) + (shares or 0)
            score = (recency * order[post] / len(rows) +
                     popularity * min(1, activity / viral) +
                     relevance * len(words & terms) / max(1, len(words)) +
                     affinity * int(author in follows))
            scores[post] = round(1000000 * score)
        ordered = sorted(rows, key=lambda row: (-scores[row[0]], row[0]))
        evidence['ranking'] = 'observed_candidates_v1'
        evidence['ranking_scores'] = [scores[r[0]] for r in ordered]
        return ordered
    return rank
