%% 网络指标数据可视化
% 读取CSV文件并生成多种可视化图表

%% 设置中文字体支持
set(0,'defaultAxesFontName', 'SimHei');
set(0,'defaultTextFontName', 'SimHei');
set(groot, 'defaultAxesTickLabelInterpreter', 'none'); % 防止特殊字符被解释
%% 执行主函数
visualizeMetricsData();

function plotQosTrend(df, targetNames, targetColumns)
    % Plot QoS trend over speed for multiple targets with Y-axis range [0, 0.2]
    % Input parameters:
    %   df: Table containing QoS data
    %   targetNames: Cell array of target names
    %   targetColumns: Column names or indices corresponding to target QoS data
    
    if nargin < 3
        error('Please provide target names and corresponding QoS data columns');
    end
    
    % Create figure with modern styling
    fig = figure('Position', [100, 100, 800, 500]);
    fig.Color = 'white';
    hold on;
    
    % Define line styles and markers for better distinction
    lineStyles = {'-', '--', '-.', ':', '- -'};
    markers = {'o', 's', 'd', '^', 'v', 'p', '*'};
    
    % Define x-axis values (speed points)
    x = [10, 15, 20, 25, 30, 35, 40];
    
    % 获取优化的颜色方案（基于parula但对比度更高）
    colors = parula(length(targetNames));
    
    % 绘制每个目标的QoS趋势
    for i = 1:length(targetNames)
        % 提取数据
        if isnumeric(targetColumns{i})
            y = df{1:min(end, length(x)), targetColumns{i}};
        else
            y = df{1:min(end, length(x)), targetColumns{i}};
        end
        
        % 循环选择线型和标记
        lineStyleIdx = mod(i-1, length(lineStyles)) + 1;
        markerIdx = mod(i-1, length(markers)) + 1;
        
        % 绘制带标记的线条
        plot(x(1:length(y)), y, 'LineWidth', 2, ...
            'Color', colors(i,:), ...
            'LineStyle', lineStyles{lineStyleIdx}, ...
            'Marker', markers{markerIdx}, ...
            'MarkerSize', 7, ...
            'MarkerFaceColor', colors(i,:), ...
            'DisplayName', targetNames{i});
    end
    

    xlabel('Speed (m/s)', 'FontName', 'Arial', 'FontSize', 12);
    ylabel('handover rate', 'FontName', 'Arial', 'FontSize', 12);
    
    % 设置坐标轴范围和刻度
    xlim([min(x), max(x)]);
    ylim([0, 0.3]);
    set(gca, 'YTick', 0:0.05:0.3);
    
    % 美化网格
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3, 'MinorGridAlpha', 0.15);
    
    % 设置坐标轴样式
    set(gca, 'FontName', 'Arial', 'FontSize', 10);
    set(gca, 'Box', 'off');
    set(gca, 'LineWidth', 1);
    
    % 添加图例
    legend('Location', 'best', 'FontName', 'Arial', 'FontSize', 10, 'Box', 'off');
    
    % ...
    
    % 绘制所有线条后...
    % 创建局部放大图

    
    % 保存高质量图像
    print(generatedOutputPath('handover_rate_trend_0_0.2.png'), '-dpng', '-r300');
end
%% 读取数据函数
function df = readMetricsData(filePath)
    try
        df = readtable(filePath);
        fprintf('成功读取数据，共%d行，%d列\n', height(df), width(df));
    catch
        fprintf('错误：未找到%s文件\n', filePath);
        % 生成模拟数据
        df = generateSampleData();
    end
end

%% 生成模拟数据函数
function df = generateSampleData(nSamples)
    if nargin < 1
        nSamples = 50;
    end
    
    % 设置随机种子以确保结果可复现
    rng(42);
    
    % 生成QoS数据（随时间递减的趋势+随机波动）
    qos = 10 - linspace(0, 9, nSamples)' * 0.1 + randn(nSamples, 1) * 0.5;
    
    % 生成切换率（略微递增）
    handoverRate = 0.129 + linspace(0, nSamples-1, nSamples)' * 0.00005 + randn(nSamples, 1) * 0.0005;
    
    % 生成比特率（略微递增的大数值）
    bitrate = 522997247638.3711 + linspace(0, nSamples-1, nSamples)' * 100000 + randn(nSamples, 1) * 50000;
    
    % 生成失败率（保持为0）
    failure = zeros(nSamples, 1);
    
    % 生成U_B, U_C, U_D（U_B较大，U_C为负值，U_D较小）
    uB = 24443.63 * ones(nSamples, 1) + randn(nSamples, 1) * 0.1;
    uC = -4870.0 * ones(nSamples, 1) + randn(nSamples, 1) * 0.1;
    uD = 225.39 * ones(nSamples, 1) + randn(nSamples, 1) * 0.01;
    
    % 创建表格
    df = table(qos, handoverRate, bitrate, failure, uB, uC, uD, ...
        'VariableNames', {'QOS', 'handover_rate', 'bitrate', 'failure', 'U_B', 'U_C', 'U_D'});
    
    % 保存为CSV文件（可选）
    writetable(df, generatedOutputPath('metrics_data.csv'));
    fprintf('已生成%d条模拟数据并保存到独立输出目录中的metrics_data.csv\n', nSamples);
end


%% 绘制切换率与失败率关系散点图
function plotHandoverVsFailure(df)
    figure('Position', [100, 100, 800, 500]);
    scatter(df.handover_rate, df.failure, 30, [0 0.5 0], 'filled', 'MarkerFaceAlpha', 0.5);
    title('切换率与失败率关系');
    xlabel('切换率');
    ylabel('失败率');
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3);
    
    % 保存图像
    print(generatedOutputPath('handover_vs_failure.png'), '-dpng', '-r300');
end

%% 绘制各指标箱线图
function plotBoxplot(df)
    figure('Position', [100, 100, 1000, 600]);
    
    % 排除bitrate列（数值太大，影响其他指标显示）
    data = table2array(df(:, {'QOS', 'handover_rate', 'failure', 'U_B', 'U_C', 'U_D'}));
    boxplot(data, 'Labels', {'QOS', '切换率', '失败率', 'U_B', 'U_C', 'U_D'});
    title('各指标分布箱线图');
    ylabel('值');
    set(gca, 'XTickLabelRotation', 45);
    
    % 保存图像
    print(generatedOutputPath('metrics_boxplot.png'), '-dpng', '-r300');
end

%% 绘制相关系数热图
function plotCorrelationHeatmap(df)
    figure('Position', [100, 100, 800, 700]);
    
    % 计算相关系数矩阵
    corrMatrix = corr(table2array(df(:, {'QOS', 'handover_rate', 'bitrate', 'failure', 'U_B', 'U_C', 'U_D'})));
    
    % 创建热图
    h = heatmap(corrMatrix, 'Colormap', jet, 'FontSize', 10);
    h.Title = '各指标相关系数热图';
    h.XLabel = '指标';
    h.YLabel = '指标';
    h.XDisplayLabels = {'QOS', '切换率', '比特率', '失败率', 'U_B', 'U_C', 'U_D'};
    h.YDisplayLabels = {'QOS', '切换率', '比特率', '失败率', 'U_B', 'U_C', 'U_D'};
    
    % 设置颜色条格式
    colorbar;
    caxis([-1 1]);
    
    % 保存图像
    print(generatedOutputPath('correlation_heatmap.png'), '-dpng', '-r300');
end

%% 绘制U_B、U_C、U_D对比图
function plotUtilityComparison(df)
    figure('Position', [100, 100, 1000, 600]);
    
    % 绘制柱状图
    x = 1:height(df);
    barWidth = 0.25;
    bar(x - barWidth, df.U_B, barWidth, 'FaceColor', [0.2 0.6 0.8], 'EdgeColor', 'none');
    hold on;
    bar(x, df.U_C, barWidth, 'FaceColor', [0.9 0.6 0.1], 'EdgeColor', 'none');
    bar(x + barWidth, df.U_D, barWidth, 'FaceColor', [0.2 0.7 0.2], 'EdgeColor', 'none');
    
    % 设置图表属性
    title('U_B、U_C、U_D对比');
    xlabel('样本');
    ylabel('效用值');
    legend('U_B', 'U_C', 'U_D', 'Location', 'best');
    set(gca, 'XTick', x, 'XTickLabel', arrayfun(@(x) sprintf('S%d', x), x, 'UniformOutput', false));
    grid on;
    grid minor;
    set(gca, 'GridAlpha', 0.3);
    xlim([0.5, length(x) + 0.5]);
    hold off;
    
    % 保存图像
    print(generatedOutputPath('utility_comparison.png'), '-dpng', '-r300');
end
%% 主函数
function visualizeMetricsData(filePath)
    if nargin < 1
        filePath = projectInputPath('metrics_datahandv.csv');
    end
    
    % 读取数据
    df = readMetricsData(filePath);
    
    % 显示数据基本信息
    disp('数据基本信息：');
    summary(df);
    targetNames = {'RSS', 'RSS-H','DQN'};
    targetColumns = {'handover_rate', 'handover_rate2','handover_rate3'};
    % 绘制各种图表
    plotQosTrend(df,targetNames,targetColumns);
    %plotHandoverVsFailure(df);
    %plotBoxplot(df);
    %plotCorrelationHeatmap(df);
    %plotUtilityComparison(df);
end

%% Paths added during directory organization (2026-10-21)
function path = projectInputPath(fileName)
    projectRoot = fileparts(fileparts(fileparts(mfilename('fullpath'))));
    path = fullfile(projectRoot, 'experiments', 'historical', 'tables', fileName);
end

function path = generatedOutputPath(fileName)
    [scriptDir, scriptName] = fileparts(mfilename('fullpath'));
    projectRoot = fileparts(fileparts(scriptDir));
    outputDir = fullfile(projectRoot, 'experiments', 'new_runs', 'plots', 'matlab', scriptName);
    if ~exist(outputDir, 'dir')
        mkdir(outputDir);
    end
    path = fullfile(outputDir, fileName);
end
