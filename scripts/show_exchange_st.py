import sqlite3
import pandas as pd
import streamlit as st
from datetime import datetime, timedelta
import plotly.graph_objects as go
from plotly.subplots import make_subplots

# Page configuration for mobile-friendly design
st.set_page_config(
    page_title="실시간 환율 모니터",
    page_icon="currency_exchange",
    layout="wide",
    initial_sidebar_state="collapsed"
)

# Database path
DB_PATH = "C:/work/exchange/stock_all.db"

def get_db_connection():
    """Create database connection."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def get_today_data():
    """Get all exchange rate data for today."""
    today = datetime.now().date()
    conn = get_db_connection()
    query = """
    SELECT ticker, last_updated, query_time, price
    FROM exchange_history
    WHERE DATE(query_time) = ?
    ORDER BY query_time ASC
    """
    df = pd.read_sql_query(query, conn, params=[str(today)])
    conn.close()
    return df

def get_data_closest_to_time(df, target_hour=16, target_minute=0):
    """
    Get data closest to target time (default 16:00).
    Calculate difference between time and target time, find minimum.
    """
    if df.empty:
        return None
    
    df_copy = df.copy()
    df_copy['hour'] = pd.to_datetime(df_copy['query_time']).dt.hour
    df_copy['minute'] = pd.to_datetime(df_copy['query_time']).dt.minute
    
    # Calculate time difference in minutes from target time
    df_copy['time_diff'] = abs((df_copy['hour'] - target_hour) * 60 + (df_copy['minute'] - target_minute))
    
    # Find row with minimum time difference
    min_diff_idx = df_copy['time_diff'].idxmin()
    return df_copy.loc[min_diff_idx]

def get_7day_data():
    """Get exchange rate data for the last 7 days."""
    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=6)
    conn = get_db_connection()
    query = """
    SELECT ticker, last_updated, query_time, price
    FROM exchange_history
    WHERE DATE(query_time) BETWEEN ? AND ?
    ORDER BY query_time ASC
    """
    df = pd.read_sql_query(query, conn, params=[str(start_date), str(end_date)])
    conn.close()
    return df, start_date, end_date

def get_14day_data():
    """Get exchange rate data for the last 14 days."""
    end_date = datetime.now().date()
    start_date = end_date - timedelta(days=13)
    conn = get_db_connection()
    query = """
    SELECT ticker, last_updated, query_time, price
    FROM exchange_history
    WHERE DATE(query_time) BETWEEN ? AND ?
    ORDER BY query_time ASC
    """
    df = pd.read_sql_query(query, conn, params=[str(start_date), str(end_date)])
    conn.close()
    return df, start_date, end_date

def get_daily_closest_data(df):
    """
    For each day, get the data closest to 16:00.
    Returns a DataFrame with one row per day.
    """
    if df.empty:
        return pd.DataFrame()
    
    df_copy = df.copy()
    df_copy['date'] = pd.to_datetime(df_copy['query_time']).dt.date
    df_copy['hour'] = pd.to_datetime(df_copy['query_time']).dt.hour
    df_copy['minute'] = pd.to_datetime(df_copy['query_time']).dt.minute
    
    # Calculate time difference from 16:00
    df_copy['time_diff'] = abs((df_copy['hour'] - 16) * 60 + (df_copy['minute'] - 0))
    
    # For each date, find the row with minimum time difference
    daily_data = df_copy.loc[df_copy.groupby('date')['time_diff'].idxmin()]
    
    return daily_data

def format_datetime(dt_str):
    """Format datetime string for display."""
    dt = pd.to_datetime(dt_str)
    return dt.strftime("%Y-%m-%d %H:%M")

def format_time(dt_str):
    """Format time only for display."""
    dt = pd.to_datetime(dt_str)
    return dt.strftime("%H:%M")

def format_date(dt_str):
    """Format date only for display."""
    dt = pd.to_datetime(dt_str)
    return dt.strftime("%Y-%m-%d")

# Custom CSS for mobile-friendly design
st.markdown("""
<style>
    .main-header {
        text-align: center;
        padding: 1rem 0;
    }
    .metric-card {
        background-color: #f0f2f6;
        padding: 1rem;
        border-radius: 0.5rem;
        margin: 0.5rem 0;
    }
    .stat-table {
        width: 100%;
        border-collapse: collapse;
    }
    .stat-table th, .stat-table td {
        padding: 0.5rem;
        text-align: left;
        border-bottom: 1px solid #ddd;
    }
    .stat-table th {
        background-color: #f8f9fa;
        font-weight: bold;
    }
    .range-display {
        background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
        color: white;
        padding: 1.5rem;
        border-radius: 0.75rem;
        text-align: center;
        margin: 1rem 0;
    }
    .stButton>button {
        width: 100%;
        padding: 0.75rem;
        font-size: 1.1rem;
        border-radius: 0.5rem;
    }
</style>
""", unsafe_allow_html=True)

# Main app
def main():
    # Header with title and current date/time
    st.markdown("""
    <div class="main-header">
        <h1>실시간 환율 모니터</h1>
        <p style="color: #666; font-size: 0.9rem;">Exchange Rate Information Service</p>
    </div>
    """, unsafe_allow_html=True)
    
    # Current date and time
    current_time = datetime.now()
    st.markdown(f"""
    <div style="text-align: center; color: #666; margin-bottom: 1rem;">
        <strong>Current Time:</strong> {current_time.strftime("%Y-%m-%d %H:%M:%S")}
    </div>
    """, unsafe_allow_html=True)
    
    # Load button - only loads data when clicked
    if st.button("오늘 데이터 불러오기", key="load_button", icon=":material/download:"):
        st.session_state.data_loaded = True
    
    # Check if data should be loaded
    if not st.session_state.get('data_loaded', False):
        st.info("Click the button above to load today's exchange rate data.")
        return
    
    # Load today's data
    with st.spinner("Loading exchange rate data..."):
        today_df = get_today_data()
    
    ticker = "KRW/USD"
    if today_df.empty:
        st.warning("No exchange rate data available for today.")
        today_high = 0.0
        today_high_time = 0.0
        today_low = 0.0
        today_low_time = 0.0
        current_price = 0.0
        current_update_time = datetime.now()
        #return
    else:
        # Convert query_time to datetime
        today_df['query_time'] = pd.to_datetime(today_df['query_time'])
        
        # Get ticker name
        ticker = today_df['ticker'].iloc[0] if 'ticker' in today_df.columns else "KRW/USD"
        
        # Today's min and max
        min_price = today_df['price'].min()
        max_price = today_df['price'].max()
        min_time = format_time(today_df.loc[today_df['price'] == min_price, 'query_time'].iloc[0])
        max_time = format_time(today_df.loc[today_df['price'] == max_price, 'query_time'].iloc[0])
        
        # Today's Range Display
        st.markdown(f"""
        <div class="range-display">
            <h2 style="margin: 0;">Today's Range</h2>
            <p style="margin: 0.5rem 0; font-size: 1.2rem;">
                Min: {min_price:.2f} ({min_time}) | Max: {max_price:.2f} ({max_time})
            </p>
            <p style="margin: 0; font-size: 0.9rem; opacity: 0.9;">
                environmental_info_service
            </p>
        </div>
        """, unsafe_allow_html=True)
        
        # Interactive Graph for today's data
        st.markdown("### Today's Exchange Rate Trend")
        fig = go.Figure()
        fig.add_trace(go.Scatter(
            x=today_df['query_time'],
            y=today_df['price'],
            mode='lines+markers',
            name='Exchange Rate',
            line=dict(color='#667eea', width=2),
            marker=dict(size=4),
            hovertemplate='<b>Time:</b> %{x}<br><b>Price:</b> %{y:.2f}<extra></extra>'
        ))
        fig.update_layout(
            title=f"{ticker} - Today's Trend",
            xaxis_title="Time",
            yaxis_title="Price",
            hovermode='x unified',
            template='plotly_white',
            height=400,
            margin=dict(l=0, r=0, t=40, b=0),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
        )
        st.plotly_chart(fig, use_container_width=True, config={'displayModeBar': False})
        
        # Statistics Table
        st.markdown("### Statistics")
        
        # Current price (latest)
        current_price = today_df['price'].iloc[-1]
        current_update_time = format_datetime(today_df['query_time'].iloc[-1])
        
        # Today's high and low with times
        today_high = max_price
        today_high_time = max_time
        today_low = min_price
        today_low_time = min_time
    
    # Get 7-day data for statistics
    seven_day_df, start_date, end_date = get_7day_data()
    
    if not seven_day_df.empty:
        seven_day_df['query_time'] = pd.to_datetime(seven_day_df['query_time'])
        daily_data = get_daily_closest_data(seven_day_df)
        
        if not daily_data.empty:
            # 7-day average
            seven_day_avg = daily_data['price'].mean()
            
            # 7-day high with date
            seven_day_high = daily_data['price'].max()
            seven_day_high_date = format_date(daily_data.loc[daily_data['price'] == seven_day_high, 'query_time'].iloc[0])
            
            # 7-day low with date
            seven_day_low = daily_data['price'].min()
            seven_day_low_date = format_date(daily_data.loc[daily_data['price'] == seven_day_low, 'query_time'].iloc[0])
        else:
            seven_day_avg = seven_day_high = seven_day_low = 0
            seven_day_high_date = seven_day_low_date = "N/A"
    else:
        seven_day_avg = seven_day_high = seven_day_low = 0
        seven_day_high_date = seven_day_low_date = "N/A"
    
    # Create statistics table
    stats_data = {
        'Metric': [
            'Current Price',
            "Today's High",
            "Today's Low",
            '7-Day Average',
            '7-Day High',
            '7-Day Low'
        ],
        'Value': [
            f"{current_price:.2f}",
            f"{today_high:.2f}",
            f"{today_low:.2f}",
            f"{seven_day_avg:.2f}",
            f"{seven_day_high:.2f}",
            f"{seven_day_low:.2f}"
        ],
        'Time/Date': [
            current_update_time,
            today_high_time,
            today_low_time,
            f"{start_date} ~ {end_date}",
            seven_day_high_date,
            seven_day_low_date
        ]
    }
    
    stats_df = pd.DataFrame(stats_data)
    
    # Display statistics table with custom styling
    st.markdown("""
    <style>
    .stats-container {
        overflow-x: auto;
    }
    .stats-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 0.95rem;
    }
    .stats-table th {
        background-color: #667eea;
        color: white;
        padding: 0.75rem;
        text-align: left;
    }
    .stats-table td {
        padding: 0.75rem;
        border-bottom: 1px solid #e0e0e0;
    }
    .stats-table tr:nth-child(even) {
        background-color: #f8f9fa;
    }
    </style>
    """, unsafe_allow_html=True)
    
    st.markdown('<div class="stats-container">', unsafe_allow_html=True)
    st.dataframe(
        stats_df,
        hide_index=True,
        use_container_width=True,
        column_config={
            "Metric": st.column_config.TextColumn("Metric", width="medium"),
            "Value": st.column_config.TextColumn("Value", width="small"),
            "Time/Date": st.column_config.TextColumn("Time/Date", width="large")
        }
    )
    st.markdown('</div>', unsafe_allow_html=True)
    
    # 2-Week Trend
    st.markdown("### 2-Week Exchange Rate Trend")
    
    # Get 14-day data
    fourteen_day_df, start_date_14, end_date_14 = get_14day_data()
    
    if not fourteen_day_df.empty:
        fourteen_day_df['query_time'] = pd.to_datetime(fourteen_day_df['query_time'])
        daily_data_14 = get_daily_closest_data(fourteen_day_df)
        
        if not daily_data_14.empty:
            daily_data_14 = daily_data_14.sort_values('query_time')
            
            fig_14 = go.Figure()
            fig_14.add_trace(go.Scatter(
                x=daily_data_14['query_time'],
                y=daily_data_14['price'],
                mode='lines+markers',
                name='Daily Close (16:00)',
                line=dict(color='#764ba2', width=2),
                marker=dict(size=8),
                hovertemplate='<b>Date:</b> %{x|%Y-%m-%d}<br><b>Price:</b> %{y:.2f}<extra></extra>'
            ))
            fig_14.update_layout(
                title=f"{ticker} - 14-Day Trend (Daily Close at 16:00)",
                xaxis_title="Date",
                yaxis_title="Price",
                hovermode='x unified',
                template='plotly_white',
                height=400,
                margin=dict(l=0, r=0, t=40, b=0)
            )
            st.plotly_chart(fig_14, use_container_width=True, config={'displayModeBar': False})
        else:
            st.info("No 14-day trend data available.")
    else:
        st.info("No 14-day trend data available.")
    
    # Refresh button at bottom
    st.markdown("---")
    if st.button("environmental_info_service", key="refresh_button", icon=":material/refresh:"):
        st.session_state.data_loaded = False
        st.rerun()

if __name__ == "__main__":
    main()