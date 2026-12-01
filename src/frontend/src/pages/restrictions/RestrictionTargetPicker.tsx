import { useEffect, useId, useState } from 'react';
import { Select, type SelectProps } from 'antd';
import type { RestrictionTargetType } from '../../api/enums';
import { errorText } from '../../api/errorPolicy';
import { SEARCH_Q_MAX, searchQLength, useSecuritySearch } from '../../api/marketQueries';
import { useStrategyInstances, useStrategyTemplates } from '../../api/strategyQueries';
import { searchErrorText } from '../../lib/searchText';

type SelectionProps = { value: string; onChange: (id: string) => void };
type TargetOption = { value: string; label: string; name: string };
type TargetSelectProps = SelectionProps & {
  options: TargetOption[];
  placeholder: string;
  emptyText: string;
  loading: boolean;
  error?: string;
  showSearch?: SelectProps<string, TargetOption>['showSearch'];
};

function TargetSelect({
  value, onChange, options, placeholder, emptyText, loading, error,
  showSearch = { optionFilterProp: 'name' },
}: TargetSelectProps) {
  const id = useId();
  const status = error
    ? <span role="alert" data-testid="restriction-target-error">目标加载失败：{error}</span>
    : loading
      ? <span role="status" data-testid="restriction-target-loading">正在加载目标…</span>
      : <span data-testid="restriction-target-empty">{emptyText}</span>;

  return (
    <div>
      <label htmlFor={id}>目标</label>
      <Select<string, TargetOption>
        id={id}
        style={{ display: 'block', width: 240 }}
        popupMatchSelectWidth={360}
        showSearch={showSearch}
        allowClear
        value={value || undefined}
        onChange={(selected) => onChange(selected ?? '')}
        options={options}
        placeholder={placeholder}
        loading={loading}
        notFoundContent={status}
      />
    </div>
  );
}

function SecurityTargetPicker({ value, onChange }: SelectionProps) {
  const [search, setSearch] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const term = search.trim();
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(term), 250);
    return () => clearTimeout(timer);
  }, [term]);
  const tooLong = searchQLength(term) > SEARCH_Q_MAX;
  const query = useSecuritySearch(term === debouncedSearch && !tooLong ? term : '');
  const loading = !!term && !tooLong && (term !== debouncedSearch || query.isLoading);
  const options = query.isError ? [] : (query.data?.items ?? []).map(({ security_code, name }) => ({
    value: security_code, name, label: `${name} · ${security_code}`,
  }));

  return (
    <TargetSelect
      value={value}
      onChange={(id) => { setSearch(''); onChange(id); }}
      options={options}
      placeholder="搜索证券代码或名称"
      showSearch={{ searchValue: search, onSearch: setSearch, filterOption: false }}
      loading={loading}
      error={query.isError ? searchErrorText(query.error) : undefined}
      emptyText={tooLong ? `搜索词最多 ${SEARCH_Q_MAX} 个字符` : term ? '无匹配证券' : '请输入证券代码或名称'}
    />
  );
}

function StrategyTargetPicker(props: SelectionProps) {
  const query = useStrategyTemplates();
  const options = query.isError ? [] : (query.data?.items ?? []).map(({ id, name, key }) => ({
    value: id, name, label: `${name} · ${key}`,
  }));
  return <TargetSelect {...props} options={options} placeholder="搜索策略名称" emptyText="无匹配策略"
    loading={query.isLoading} error={query.isError ? errorText(query.error) : undefined} />;
}

function InstanceTargetPicker(props: SelectionProps) {
  const query = useStrategyInstances();
  const options = query.isError ? [] : (query.data?.items ?? []).map(({ id, strategy_name, name, security_code }) => {
    const securityLabel = name || security_code;
    return {
      value: id,
      name: strategy_name,
      label: securityLabel ? `${strategy_name} · ${securityLabel}` : strategy_name,
    };
  });
  return <TargetSelect {...props} options={options} placeholder="搜索策略实例名称" emptyText="无匹配策略实例"
    loading={query.isLoading} error={query.isError ? errorText(query.error) : undefined} />;
}

export function RestrictionTargetPicker({ type, ...props }: SelectionProps & { type: RestrictionTargetType }) {
  if (type === 'security') return <SecurityTargetPicker {...props} />;
  if (type === 'strategy') return <StrategyTargetPicker {...props} />;
  return <InstanceTargetPicker {...props} />;
}
